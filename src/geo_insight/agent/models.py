from collections import deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from math import ceil
from time import monotonic
from typing import Protocol
from urllib.error import HTTPError

from pydantic import BaseModel

from geo_insight.agent.budgets import AttemptRequest, Usage
from geo_insight.agent.events import append_event
from geo_insight.agent.run_store import RunService
from geo_insight.core.access import Actor, Ref
from geo_insight.security.redaction import PRIVATE_CHAT


@dataclass(frozen=True)
class ToolOption:
    name: str
    fields: dict[str, type]
    description: str


@dataclass(frozen=True)
class SuggestedTool:
    name: str
    arguments: dict[str, object]
    call_id: str | None = None


@dataclass(frozen=True)
class ToolExchange:
    call: SuggestedTool
    result: str


@dataclass(frozen=True)
class ModelRequest:
    action_id: str
    task_id: str
    model: str
    text: str
    reserved_input_tokens: int
    max_output_tokens: int
    response_schema: type[BaseModel] | None = None
    tool_options: tuple[ToolOption, ...] = ()
    allowed_evidence_ids: frozenset[str] = frozenset()
    contains_private: bool = False
    kind: str = "model"
    plain_text: bool = False
    tool_history: tuple[ToolExchange, ...] = ()


@dataclass(frozen=True)
class ModelReply:
    model: str
    structured: dict | None
    tool_calls: tuple[SuggestedTool, ...]
    input_tokens: int | None
    output_tokens: int | None
    text: str | None = None
    finish_reason: str | None = None


def probe_payload_digest(request: ModelRequest) -> str:
    if not request.tool_history:
        return sha256(request.text.encode()).hexdigest()
    payload = json.dumps([request.text, [asdict(turn) for turn in request.tool_history]],
                         ensure_ascii=False, sort_keys=True)
    return sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class ProviderGrant:
    external_allowed: bool = False
    private_allowed: bool = False
    model: str | None = None
    input_micros_per_million: int | None = None
    output_micros_per_million: int | None = None
    approved_probe_hashes: frozenset[str] = frozenset()
    live_run: Ref | None = None

    def _cost(self, input_tokens: int, output_tokens: int) -> int:
        rates = (self.input_micros_per_million, self.output_micros_per_million)
        if any(type(rate) is not int or rate < 0 for rate in rates):
            raise PermissionError("Model pricing is not configured")
        return ceil((input_tokens * rates[0] + output_tokens * rates[1]) / 1_000_000)


class ModelProvider(Protocol):
    is_external: bool

    def invoke(self, request: ModelRequest, *, timeout: float) -> ModelReply: ...


class ScriptedProvider:
    is_external = False

    def __init__(self, replies: Iterable[ModelReply]) -> None:
        self._replies = deque(replies)
        self.timeouts: list[float] = []

    def invoke(self, request: ModelRequest, *, timeout: float) -> ModelReply:
        self.timeouts.append(timeout)
        if not self._replies:
            raise RuntimeError("Offline provider has no reply for this request")
        return self._replies.popleft()


class ModelService:
    def __init__(self, runs: RunService, provider: ModelProvider, grant: ProviderGrant) -> None:
        self.runs = runs
        self.provider = provider
        self.grant = grant

    def call_model(self, actor: Actor, run: Ref, request: ModelRequest) -> ModelReply:
        cost = 0
        if sum((request.response_schema is not None, bool(request.tool_options), request.plain_text)) != 1:
            raise ValueError("Choose one response mode: plain text, JSON or tool selection")
        if len(request.tool_history) > 8 or any(not turn.call.call_id or len(turn.result.encode()) > 4096
                                               for turn in request.tool_history):
            raise ValueError("Tool dialogue requires bounded, identified native tool results")
        if (
            type(request.reserved_input_tokens) is not int or request.reserved_input_tokens < 1
            or type(request.max_output_tokens) is not int or request.max_output_tokens < 1
        ):
            raise ValueError("Model request requires positive token reservations")
        if self.provider.is_external:
            if not self.grant.external_allowed or self.grant.model != request.model:
                raise PermissionError("External model is not authorized for this request")
            if (PRIVATE_CHAT.search(request.text) or any(PRIVATE_CHAT.search(turn.result) for turn in request.tool_history)
                or (request.contains_private and not self.grant.private_allowed)):
                raise PermissionError("Private evidence may not enter this external request")
            if self.grant.live_run != run and probe_payload_digest(request) not in self.grant.approved_probe_hashes:
                raise PermissionError("Model prompt is outside the approved probe scope")
            cost = self.grant._cost(request.reserved_input_tokens, request.max_output_tokens)
        attempt = AttemptRequest(request.action_id, request.task_id, request.model, request.kind,
                                 request.reserved_input_tokens + request.max_output_tokens, cost, paid=cost > 0)
        ticket = self.runs.reserve(actor, run, attempt)
        if not self.runs.authorize_attempt(actor, ticket):
            raise RuntimeError("Model attempt was already consumed or not available")
        start = monotonic()
        measured = None
        status = "failed"
        http_status = None
        reply_received = False
        failure_type = None
        try:
            reply = self.provider.invoke(request, timeout=ticket.timeout)
            reply_received = True
            if reply.input_tokens is not None and reply.output_tokens is not None:
                actual_cost = self.grant._cost(reply.input_tokens, reply.output_tokens) if self.provider.is_external else 0
                measured = Usage(reply.input_tokens, reply.output_tokens, actual_cost, monotonic() - start)
            self._validate(request, reply)
            status = "completed"
            return reply
        except HTTPError as error:
            http_status = error.code
            failure_type = type(error).__name__
            raise
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
            failure_type = type(error).__name__
            raise
        finally:
            self.runs.settle(actor, ticket, measured)
            if self.grant.live_run == run:
                fields = {"model": request.model, "state": status, "action_id": request.action_id,
                          "input_tokens": measured.input_tokens if measured else None,
                          "output_tokens": measured.output_tokens if measured else None,
                          "error_type": failure_type,
                          "http_status": http_status or (200 if reply_received else None)}
                with self.runs.store.transaction() as con:
                    append_event(con, run, "model_call", fields)

    def _validate(self, request: ModelRequest, reply: ModelReply) -> None:
        if reply.model != request.model:
            raise ValueError("Provider returned another model revision")
        expected_finish = "tool_calls" if request.tool_options else "stop"
        if reply.finish_reason is not None and reply.finish_reason != expected_finish:
            raise ValueError("Provider did not report the expected model completion")
        if request.plain_text:
            if not reply.text or reply.tool_calls or reply.structured is not None:
                raise ValueError("Model response lacks a plain text answer")
            return
        if request.response_schema:
            if reply.structured is None or reply.tool_calls:
                raise ValueError("Model response lacks the structured object")
            value = request.response_schema.model_validate(reply.structured, strict=True).model_dump()
            self._check_evidences(value, request.allowed_evidence_ids)
            return
        tools = {tool.name: tool for tool in request.tool_options}
        if len(reply.tool_calls) != 1 or reply.structured is not None:
            raise ValueError("Model must select one authorized tool per step")
        call = reply.tool_calls[0]
        option = tools.get(call.name)
        if option is None or set(call.arguments) != set(option.fields) or any(
            type(call.arguments[key]) is not expected for key, expected in option.fields.items()
        ):
            raise ValueError("Model selected an invalid tool or its arguments are malformed")
        self._check_evidences(call.arguments, request.allowed_evidence_ids)

    def _check_evidences(self, value, allowed: frozenset[str]) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "evidence_ids":
                    if not isinstance(item, list) or any(not isinstance(ref, str) or ref not in allowed for ref in item):
                        raise ValueError("Unknown evidence references in model response")
                else:
                    self._check_evidences(item, allowed)
        elif isinstance(value, list):
            for entry in value:
                self._check_evidences(entry, allowed)
