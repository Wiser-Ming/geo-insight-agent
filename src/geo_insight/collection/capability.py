from dataclasses import dataclass
from datetime import datetime
import re


@dataclass(frozen=True)
class BrowserPermission:
    project_id: str
    account_alias: str
    approval_ref: str
    valid_from: datetime
    valid_until: datetime
    max_slots: int | None
    min_interval_seconds: float
    allow_screenshots: bool = False
    account_identity_sha256: str | None = None


def check_account_binding(permission: BrowserPermission, selector: str | None) -> str:
    digest = permission.account_identity_sha256
    if not selector or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise PermissionError("A visible account identity binding is required for live browser collection")
    return digest


def check_browser_permission(mode: str, project_id: str, permission: BrowserPermission | None,
                             now: datetime, *, planned_slots: int) -> str:
    if type(planned_slots) is not int or planned_slots < 1 or now.utcoffset() is None:
        raise ValueError("Collection requires a positive slot count and a time zone")
    if mode == "fixture":
        return "fixture"
    if mode != "browser_live":
        raise ValueError("Unknown browser collection mode")
    if (
        permission is None or permission.project_id != project_id
        or not permission.account_alias.strip() or not permission.approval_ref.strip()
        or permission.valid_from.utcoffset() is None or permission.valid_until.utcoffset() is None
        or not permission.valid_from <= now < permission.valid_until
        or (permission.max_slots is not None
            and (type(permission.max_slots) is not int or planned_slots > permission.max_slots))
        or not 0 < permission.min_interval_seconds < float("inf")
    ):
        raise PermissionError("A current platform approval covering this browser collection is required")
    return "consumer_web"
