from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from geo_insight.core.access import Actor, Ref
from geo_insight.core.store import Store
from geo_insight.evidence.lineage import LineageService


CHANNEL_CHECKS = ("official_rules", "eligibility", "publish_path", "account_access", "owner_authorization", "content_review")


@dataclass(frozen=True)
class ChannelCheck:
    state: Literal["confirmed", "denied", "unknown"]
    evidence: Ref | None = None
    checked_at: datetime | None = None
    expires_at: datetime | None = None
    conditions: tuple[str, ...] = ()


@dataclass(frozen=True)
class ChannelFee:
    kind: Literal["free", "range", "unknown"]
    currency: str | None
    minimum_minor: int | None
    maximum_minor: int | None
    unit: str | None
    verification: ChannelCheck
    scope: Literal["all", "review", "publication"] | None = None


@dataclass(frozen=True)
class ChannelAssessmentInput:
    channel_id: str
    public_entry: str | None
    reference_only: bool
    checks: dict[str, ChannelCheck]
    fees: ChannelFee | None
    process_steps: tuple[str, ...] = ()
    restrictions: tuple[str, ...] = ()
    publisher_entry: str | None = None
    platform: str | None = None
    submission_method: str | None = None


@dataclass(frozen=True)
class ChannelDecision:
    state: Literal["eligible", "pending", "blocked", "reference_only"]
    missing_checks: tuple[str, ...]
    denied_checks: tuple[str, ...]
    fees: ChannelFee | None
    details: dict[str, dict] = field(default_factory=dict)
    platform_state: str = "unknown"
    project_state: str = "unknown"


@dataclass(frozen=True)
class CitationCoverage:
    denominator: tuple[str, ...]
    panel_members: tuple[str, ...]
    inline_members: tuple[str, ...]

    def __post_init__(self) -> None:
        if (len(set(self.denominator)) != len(self.denominator)
            or not set(self.panel_members) <= set(self.denominator) or not set(self.inline_members) <= set(self.denominator)):
            raise ValueError("Citation members must be within the observation population")

    @property
    def panel(self) -> tuple[int, int]:
        return len(set(self.panel_members)), len(self.denominator)

    @property
    def inline(self) -> tuple[int, int]:
        return len(set(self.inline_members)), len(self.denominator)


@dataclass(frozen=True)
class SourceAssessmentInput:
    citations: CitationCoverage
    claim_support: Literal["supported", "partial", "conflicting", "unknown"]
    claim_evidence: tuple[Ref, ...]
    channel: ChannelAssessmentInput


@dataclass(frozen=True)
class SourceAssessment:
    citations: CitationCoverage
    claim_support: str
    claim_evidence: tuple[Ref, ...]
    feasibility: ChannelDecision


def _is_public_entry(value: str | None) -> bool:
    if not value:
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname) and parts.username is None


class ChannelService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.lineage = LineageService(store)

    def evaluate_source(self, actor: Actor, request: SourceAssessmentInput, now: datetime) -> SourceAssessment:
        for item in request.claim_evidence:
            self.lineage.trace(actor, item, "sources")
        quality = request.claim_support if request.claim_evidence else "unknown"
        return SourceAssessment(request.citations, quality, request.claim_evidence,
                                self.assess_channel(actor, request.channel, now))

    def assess_channel(self, actor: Actor, request: ChannelAssessmentInput, now: datetime, *,
                       verified_path: bool = False) -> ChannelDecision:
        if now.utcoffset() is None or not request.channel_id or set(request.checks) - set(CHANNEL_CHECKS):
            raise ValueError("Invalid channel eligibility check")
        if request.reference_only:
            return ChannelDecision("reference_only", (), (), None, {},
                                   "reference_only", "reference_only")
        outcomes = {name: self._check_state(actor, request.checks.get(name), now) for name in CHANNEL_CHECKS}
        if outcomes["publish_path"] == "confirmed" and not verified_path:
            path = request.publisher_entry
            path_check = request.checks.get("publish_path")
            required = {f"publisher_entry={path}", f"channel={request.channel_id}"}
            if not path or not _is_public_entry(path) or path_check is None or not required <= set(path_check.conditions):
                outcomes["publish_path"] = "unknown"
            else:
                with self.store.connection() as con:
                    row = con.execute(
                        "SELECT requested_url FROM public_source_reads WHERE project_id=? AND raw_digest=?",
                        (actor.project_id, path_check.evidence.object_id),
                    ).fetchone()
                if row is None or row["requested_url"] != path:
                    outcomes["publish_path"] = "unknown"
        fees = request.fees
        fee_state = self._check_state(actor, fees.verification, now) if fees else "unknown"
        if fees is not None and fee_state == "confirmed":
            if fees.kind == "unknown":
                fee_state = "unknown"
            elif (fees.kind not in {"free", "range"} or not fees.currency or not fees.unit
                  or type(fees.minimum_minor) is not int or type(fees.maximum_minor) is not int
                  or not 0 <= fees.minimum_minor <= fees.maximum_minor
                  or (fees.kind == "free" and fees.maximum_minor != 0)):
                raise ValueError("Invalid verified channel fee")
        outcomes["fees"] = fee_state
        missing = tuple(key for key, value in outcomes.items() if value == "unknown")
        denied = tuple(key for key, value in outcomes.items() if value == "denied")
        details = {name: self._detail(request.checks.get(name), state) for name, state in outcomes.items()
                   if name != "fees"}
        details["fees"] = self._fee_detail(fees, fee_state)
        platform_keys = ("official_rules", "publish_path", "content_review")
        project_keys = ("eligibility", "account_access", "owner_authorization")
        platform_state = ("blocked" if any(outcomes[key] == "denied" for key in platform_keys)
                          else "unknown" if any(outcomes[key] == "unknown" for key in platform_keys)
                          else "allowed")
        project_state = ("blocked" if any(outcomes[key] == "denied" for key in project_keys)
                         else "unknown" if any(outcomes[key] == "unknown" for key in project_keys)
                         else "authorized")
        return ChannelDecision("blocked" if denied else "pending" if missing else "eligible", missing, denied,
                               fees if fee_state == "confirmed" else None, details,
                               platform_state, project_state)

    @staticmethod
    def _detail(check: ChannelCheck | None, state: str) -> dict:
        return {
            "state": state,
            "evidence": asdict(check.evidence) if check and check.evidence else None,
            "checked_at": check.checked_at.isoformat() if check and check.checked_at else None,
            "expires_at": check.expires_at.isoformat() if check and check.expires_at else None,
            "conditions": list(check.conditions) if check else [],
        }

    @staticmethod
    def _fee_detail(fees: ChannelFee | None, state: str) -> dict:
        if fees is None:
            return {"state": state, "kind": "unknown", "currency": None, "minimum_minor": None,
                    "maximum_minor": None, "unit": None, "scope": None, "evidence": None, "checked_at": None,
                    "expires_at": None, "conditions": []}
        return {
            "state": state, "kind": fees.kind, "currency": fees.currency,
            "minimum_minor": fees.minimum_minor, "maximum_minor": fees.maximum_minor,
            "unit": fees.unit, "scope": fees.scope, **ChannelService._detail(fees.verification, state),
        }

    def _check_state(self, actor: Actor, check: ChannelCheck | None, now: datetime) -> str:
        if check is None or check.state == "unknown" or not check.evidence or not check.checked_at:
            return "unknown"
        if check.state not in {"confirmed", "denied"} or check.checked_at.utcoffset() is None:
            raise ValueError("Invalid channel evidence state or date")
        if check.expires_at is not None and (
            check.expires_at.utcoffset() is None or check.expires_at <= check.checked_at
        ):
            raise ValueError("Invalid channel evidence expiry")
        self.lineage.trace(actor, check.evidence, "sources")
        if check.checked_at > now or (check.expires_at is not None and check.expires_at <= now):
            return "unknown"
        return check.state
