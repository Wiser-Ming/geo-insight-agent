import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from hmac import compare_digest
import logging
from pathlib import Path
from secrets import token_urlsafe
from threading import Event, Lock
from time import monotonic
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from geo_insight.casework.acceptance import DeliveryTargetConflict
from geo_insight.core.access import Actor, Role, require_role
from geo_insight.core.store import Store, open_store
from geo_insight.web.deps import WebSettings
from geo_insight.web.events import event_routes
from geo_insight.web.routes import project_routes
from geo_insight.worker.case_research import process_next_case_run


COOKIE = "geo_workbench_session"
DEFAULT_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src 'self'; "
               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=1, max_length=512)


@dataclass(frozen=True)
class Session:
    actor: Actor
    csrf: str
    expires: float


def create_app(settings: WebSettings, services: Store | None = None, *, run_worker: bool = False) -> FastAPI:
    store = services or open_store(settings.data_directory / "business.sqlite3")
    assets = Path(__file__).parent
    templates = Jinja2Templates(directory=assets / "templates")
    shutdown = Event()
    @asynccontextmanager
    async def lifetime(_app):
        shutdown.clear()
        if not run_worker:
            try:
                yield
            finally:
                shutdown.set()
            return
        actor = store.local_actor(settings.project_id)

        async def runner():
            while True:
                try:
                    await asyncio.to_thread(process_next_case_run, store, actor,
                                            settings.data_directory / "workbench-checkpoints.sqlite3")
                    await asyncio.to_thread(recover_pending_collection, actor)
                except (ValueError, LookupError, OSError, RuntimeError) as error:
                    logging.getLogger(__name__).warning("Case worker stopped a run: %s", type(error).__name__)
                await asyncio.sleep(2)

        job = asyncio.create_task(runner())
        try:
            yield
        finally:
            shutdown.set()
            job.cancel()
            with suppress(asyncio.CancelledError):
                await job

    app = FastAPI(title="GEO Insight", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifetime)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[urlsplit(settings.origin).hostname])
    sessions: dict[str, Session] = {}
    guard = Lock()

    @app.middleware("http")
    async def secure_headers(request, call_next):
        response = await call_next(request)
        if "Content-Security-Policy" not in response.headers:
            response.headers["Content-Security-Policy"] = DEFAULT_CSP
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(PermissionError)
    async def permission_error(_request, _error):
        return JSONResponse({"detail": "当前操作缺少权限或超出已确认范围"}, 403)

    @app.exception_handler(LookupError)
    async def lookup_error(_request, _error):
        return JSONResponse({"detail": "未找到指定版本"}, 404)

    @app.exception_handler(DeliveryTargetConflict)
    async def target_conflict(_request, error):
        return JSONResponse({"detail": str(error)}, 409)

    @app.exception_handler(ValueError)
    async def invalid_error(_request, error):
        return JSONResponse({"detail": str(error)}, 400)

    def session_for(request: Request) -> Session:
        with guard:
            item = sessions.get(request.cookies.get(COOKIE, ""))
        if item is None or monotonic() >= item.expires:
            raise HTTPException(401, "请登录本地工作台")
        if item.actor.role == Role.LEGAL_REVIEWER:
            member = store.member_actor(item.actor.project_id, item.actor.actor_id)
            require_role(member, Role.REVIEWER)
        return item

    def actor_for(project_id: str, session: Session = Depends(session_for)) -> Actor:
        if session.actor.project_id != project_id:
            raise PermissionError("Project scope denied")
        return session.actor

    def write_actor_for(project_id: str, req: Request, session: Session = Depends(session_for)) -> Actor:
        provided = req.headers.get("X-CSRF-Token", "")
        if req.headers.get("Origin") != settings.origin or not compare_digest(provided.encode(), session.csrf.encode()):
            raise PermissionError("Local write origin or session verification failed")
        return actor_for(project_id, session)

    def open_session(actor: Actor, request: Request):
        token = token_urlsafe(32)
        csrf = token_urlsafe(32)
        at = monotonic()
        active = Session(actor, csrf, at + settings.session_seconds)
        with guard:
            for key in tuple(sessions):
                if sessions[key].expires <= at or key == request.cookies.get(COOKIE):
                    sessions.pop(key)
            sessions[token] = active
        response = JSONResponse({"project": active.actor.project_id, "csrf": csrf, "role": active.actor.role.value})
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=settings.session_seconds)
        return response

    @app.post("/session/local")
    def local_session(request: Request):
        if (settings.local_token is not None or request.headers.get("Origin") != settings.origin
            or request.headers.get("Sec-Fetch-Site") not in (None, "same-origin")
            or request.client is None or request.client.host not in {"127.0.0.1", "::1"}):
            raise HTTPException(403, "仅限本机工作台创建会话")
        return open_session(store.local_actor(settings.project_id), request)

    @app.post("/session")
    def login(body: Login, request: Request):
        if request.headers.get("Origin") != settings.origin:
            raise HTTPException(403, "登录来源与本地工作台不匹配")
        if settings.local_token and compare_digest(body.token.encode(), settings.local_token.encode()):
            return open_session(store.local_actor(settings.project_id), request)
        if settings.reviewer_token and compare_digest(body.token.encode(), settings.reviewer_token.encode()):
            member = store.member_actor(settings.project_id, settings.reviewer_id)
            require_role(member, Role.REVIEWER)
            return open_session(Actor(member.project_id, member.actor_id, Role.LEGAL_REVIEWER), request)
        raise HTTPException(401, "访问口令无效")

    @app.get("/session")
    def session_info(session: Session = Depends(session_for)):
        return {"project": session.actor.project_id, "csrf": session.csrf, "role": session.actor.role.value}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        from geo_insight.casework.disclosure import CASE_DISCLAIMER

        return templates.TemplateResponse(request=request, name="workbench.html",
                                          context={"project": settings.project_id,
                                                   "local_access": settings.local_token is None,
                                                   "reviewer_access": bool(settings.reviewer_token),
                                                   "case_disclaimer": CASE_DISCLAIMER if settings.project_id == "geo-case" else ""})

    app.mount("/static", StaticFiles(directory=assets / "static"), name="static")
    from geo_insight.web.geo_runs import collection_routes

    browser_routes, recover_pending_collection = collection_routes(store, actor_for, write_actor_for,
                                                                    shutdown_requested=shutdown.is_set)
    app.include_router(browser_routes)
    app.include_router(project_routes(store, settings.data_directory, actor_for, write_actor_for))
    app.include_router(event_routes(store, actor_for))
    return app
