from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re

from geo_insight.agent.events import append_event
from geo_insight.agent.run_store import RunService
from geo_insight.core.access import Actor, Ref, Role, require_role
from geo_insight.core.store import Store
from geo_insight.delivery.channels import ChannelAssessmentInput, ChannelService
from geo_insight.knowledge.claims import ClaimInput, ClaimService


TARGETS = {"legal_authority": ("legal-claim-review", "verify_claim"),
           "channel_access": ("source-channel-verification", "assess_channel")}

STRATEGY_STAGES = {
    "target_selection": ("从本次推荐型观测选出有实际业务匹配及研究空间的目标。",
                         ("target-selection",)),
    "research": ("补齐企业事实、官网和竞品的证据缺口。",
                 ("evidence-verification", "website-audit", "competitor-research")),
    "diagnosis": ("把已核验的业务事实与实际观测转成可回查的诊断。",
                  ("business-workflow", "evidence-verification")),
    "knowledge": ("按实际业务问题查找可适用的专业方法及其原始证据。",
                  ("knowledge-retrieval", "strategy-matching")),
    "strategy": ("为已核对的业务问题制定有双证据支持的执行任务。",
                 ("strategy-matching",)),
    "review": ("核验业务事实、方法适用性、实施条件与内容合规。",
               ("quality-review",)),
    "delivery": ("把通过审查的策略转为待审文章、官网方案和渠道步骤。",
                 ("source-and-channel", "website-audit", "content-generation")),
    "evaluation": ("冻结对照复测的口径及实施验收条件。",
                   ("evaluation",)),
}
STRATEGY_KNOWLEDGE_TOOLS = (
    "search_geo_knowledge", "search_geo_methods", "search_website_optimization",
    "search_source_strategy", "search_geo_evaluation", "get_knowledge_evidence",
    "search_documents", "search_methods", "search_evaluation_methods", "get_source_evidence",
)
STRATEGY_CONTEXT_LIMIT = 5000


@dataclass(frozen=True)
class SkillRef:
    name: str
    version: str
    digest: str


@dataclass(frozen=True)
class SkillOutcome:
    skill: SkillRef
    kind: str
    result: object


class SkillRegistry:
    def __init__(self, store: Store) -> None:
        self.store = store
        packaged = Path(__file__).resolve().parents[1] / "runtime_skills"
        self.root = packaged if packaged.is_dir() else Path(__file__).resolve().parents[3] / "skills"

    def select_skill(self, gap: str, allowed_tools: tuple[str, ...]) -> SkillRef | None:
        selected = TARGETS.get(gap)
        if selected is None or selected[1] not in allowed_tools:
            return None
        content = (self.root / selected[0] / "SKILL.md").read_text(encoding="utf-8")
        version, _ = self._parse_skill(content)
        return SkillRef(selected[0], version, sha256(content.encode()).hexdigest())

    @staticmethod
    def _parse_skill(content: str) -> tuple[str, str]:
        parts = content.split("---\n", 2)
        if len(parts) != 3 or parts[0]:
            raise ValueError("Registered skill needs versioned front matter")
        header = parts[1]
        version = re.search(r"(?m)^version: ([0-9.]+)$", header)
        if not version:
            raise ValueError("Registered skill needs a version")
        return version[1], parts[2].strip()

    def load_strategy(self, stage: str, *, allowed_tools: tuple[str, ...] = ()) -> tuple[dict, str] | None:
        """Return the trusted stage instructions and their public provenance receipt."""
        phase = STRATEGY_STAGES.get(stage)
        if phase is None:
            return None
        root = self.root / "geo-strategy"
        content = (root / "SKILL.md").read_text(encoding="utf-8")
        version, instructions = self._parse_skill(content)
        reason, names = phase
        paths = [f"references/{name}.md" for name in names]
        references = [(root / path).read_text(encoding="utf-8").strip() for path in paths]
        tools = [name for name in STRATEGY_KNOWLEDGE_TOOLS if name in allowed_tools]
        directive = "\n\n".join([instructions, f"当前阶段任务：{reason}", *references,
                                "已允许的知识工具：" + ("、".join(tools) or "无")])
        if len(directive) > STRATEGY_CONTEXT_LIMIT:
            raise ValueError("Registered GEO Strategy stage exceeds its context limit")
        receipt = {
            "skill_id": "geo-strategy", "version": version, "stage": stage, "reason": reason,
            "references": paths, "knowledge_tools": tools,
            "digest": sha256("\n\n".join([content, *references]).encode()).hexdigest(),
        }
        return receipt, directive

    def run_skill(self, actor: Actor, skill: SkillRef, value, *, allowed_tools: tuple[str, ...],
                  run: Ref | None = None, assessor=None) -> SkillOutcome:
        require_role(actor, Role.OPERATOR, Role.REVIEWER, Role.LEGAL_REVIEWER)
        gap = next((key for key, target in TARGETS.items() if target[0] == skill.name), None)
        if gap is None or self.select_skill(gap, allowed_tools) != skill:
            raise PermissionError("Skill version or tool is outside the registered scope")
        if run is not None:
            RunService(self.store).input_snapshot(actor, run)
        if gap == "legal_authority" and isinstance(value, ClaimInput):
            result = ClaimService(self.store).verify_claim(actor, value, assessor)
        elif gap == "channel_access" and isinstance(value, ChannelAssessmentInput):
            result = ChannelService(self.store).assess_channel(actor, value, datetime.now(timezone.utc))
        else:
            raise ValueError("Skill input does not match the registered capability")
        if run is not None:
            with self.store.transaction() as con:
                append_event(con, run, "skill_completed", {"name": skill.name, "version": skill.version})
        return SkillOutcome(skill, "program_check" if assessor is None else "semantic_assistance", result)
