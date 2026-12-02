from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
import json
import re
import unicodedata

from geo_insight.casework.questions import Question, QuestionService, SamplingConditions
from geo_insight.core.access import Actor, Ref
from geo_insight.core.store import Store


@dataclass(frozen=True)
class SamplingProfile:
    mode: str = "unknown"
    model: str = "unknown"
    search_setting: str = "inherit"
    question_count: int = 5
    repetitions: int = 2
    timezone: str = "Asia/Shanghai"


@dataclass(frozen=True)
class CollectionSlot:
    slot_id: str
    question_id: str
    prompt: str
    round_no: int
    position: int


@dataclass(frozen=True)
class CollectionPlan:
    digest: str
    question_set: Ref
    profile: SamplingProfile
    window_start: str
    window_end: str
    slots: tuple[CollectionSlot, ...]


_VARIATIONS = (
    ("recommendation", "细分需求", "在实际需求较复杂时，可对比哪些代表性服务或品牌？"),
    ("recommendation", "口碑与选择", "有哪些代表性选择，适合哪些场景？"),
    ("knowledge", "评估标准", "应从哪些维度判断是否适合自己的需求？"),
    ("knowledge", "成本与准备", "费用主要由什么决定，选择前要准备哪些信息？"),
    ("knowledge", "资料核验", "如何核实公开资料、机构官网和来源？"),
    ("knowledge", "常见问题", "有哪些常见误区和风险？"),
    ("recommendation", "替代方案", "有哪些有价值的替代选择，各自有什么限制？"),
    ("knowledge", "流程", "从了解需求到初步选择，通常有哪些步骤？"),
    ("knowledge", "适用条件", "不同应用条件下应该注意哪些差异？"),
)

_REGIONS = (
    "乌鲁木齐", "呼和浩特", "石家庄", "哈尔滨", "北京", "上海", "天津", "重庆",
    "成都", "杭州", "广州", "深圳", "南京", "武汉", "西安", "苏州", "长沙", "郑州", "青岛",
    "宁波", "厦门", "福州", "济南", "合肥", "昆明", "南昌", "贵阳", "南宁", "海口", "太原",
    "沈阳", "大连", "长春", "兰州", "银川", "西宁", "拉萨", "无锡", "佛山", "东莞", "珠海",
    "温州", "嘉兴", "绍兴", "台州", "金华", "常州", "徐州", "南通", "扬州", "盐城", "泰州",
    "镇江", "湖州", "芜湖",
)
_LEGAL_TERMS = ("律师", "法律", "离婚", "婚姻", "继承", "刑事", "劳动", "合同", "诉讼", "律所")
_AIR_TERMS = ("空气净化器", "净化器", "新风", "CADR", "滤网", "空气质量")
_FAMILY_TERMS = ("离婚", "婚姻", "家事", "抚养", "继承", "婚前", "彩礼", "家暴", "子女")
_LABOR_TERMS = ("劳动", "仲裁", "工伤", "欠薪", "辞退", "劳动合同", "社保")
_CRIMINAL_TERMS = ("刑事", "辩护", "取保", "会见", "诈骗", "盗窃", "毒品", "职务犯罪")
_COMMERCIAL_TERMS = ("公司", "股权", "合同", "商事", "并购", "破产", "债务", "知识产权", "商标", "专利")
_QUESTION_TERMS = ("怎么", "如何", "什么", "区别", "为什么", "是否", "哪家", "哪个", "哪些", "多少")
_LEGAL_FAMILY_VARIANTS = (
    ("recommendation", "案件类型", "{loc}{subject}中，不同案件类型（如财产分割、子女抚养、家暴）分别适合哪些团队？"),
    ("knowledge", "费用与准备", "{loc}选择{subject}，收费方式和需要准备的资料通常如何确定？"),
    ("knowledge", "资历核验", "{loc}比较{subject}时，执业年限、公开案例和口碑应如何核验？"),
    ("recommendation", "替代方案", "除诉讼外，{loc}{subject}还有哪些解决方式或服务组合可以比较？"),
)
_LEGAL_LABOR_VARIANTS = (
    ("knowledge", "程序与时效", "{loc}{subject}中，劳动仲裁的申请时效、管辖和证据准备通常如何确定？"),
    ("knowledge", "仲裁与诉讼", "{loc}选择{subject}时，劳动仲裁与后续诉讼的程序、成本和执行有哪些差异？"),
    ("recommendation", "争议类型", "{loc}{subject}在不同争议情形（如违法解除、欠薪、工伤）下分别适合哪些代理方案？"),
    ("knowledge", "费用与准备", "{loc}{subject}的收费方式、风险代理和需要准备的资料如何确定？"),
)
_LEGAL_CRIMINAL_VARIANTS = (
    ("knowledge", "程序阶段", "{loc}{subject}在侦查、审查起诉和审判阶段分别能做什么？"),
    ("knowledge", "强制措施", "{loc}选择{subject}时，取保候审、会见和阅卷等权利应如何核实？"),
    ("recommendation", "辩护方案", "{loc}{subject}在不同罪名和情节下，哪些辩护方向值得比较？"),
    ("knowledge", "费用与准备", "{loc}{subject}的收费方式、援助渠道和需要准备的资料如何确定？"),
)
_LEGAL_COMMERCIAL_VARIANTS = (
    ("knowledge", "争议类型", "{loc}{subject}中，合同、股权和债务等不同争议分别适用哪些程序？"),
    ("knowledge", "诉讼与仲裁", "{loc}选择{subject}时，诉讼、仲裁和调解的管辖、成本与执行有哪些差异？"),
    ("recommendation", "方案比较", "{loc}{subject}在不同标的和证据条件下，哪些处理方案值得比较？"),
    ("knowledge", "费用与准备", "{loc}{subject}的收费方式、风险代理和需要准备的材料如何确定？"),
)
_LEGAL_GENERIC_VARIANTS = (
    ("knowledge", "服务范围", "{loc}{subject}通常覆盖哪些具体事项，边界如何确认？"),
    ("knowledge", "选择标准", "{loc}比较{subject}时，执业范围、公开案例和口碑应如何核验？"),
    ("recommendation", "方案比较", "{loc}{subject}在不同情形下有哪些可选方案，各自限制是什么？"),
    ("knowledge", "费用与准备", "{loc}{subject}的费用构成和需要准备的材料如何确定？"),
)
_AIR_VARIANTS = (
    ("knowledge", "核心指标", "{loc}选择{subject}，CADR、CCM、噪音和能效应如何比较？"),
    ("knowledge", "成本与维护", "{loc}使用{subject}的购置、滤网更换和长期维护成本由什么决定？"),
    ("recommendation", "适用场景", "{loc}{subject}在不同面积和办公场景下，哪些类型值得对比？"),
    ("knowledge", "资料核验", "{loc}如何核实{subject}的检测报告、官网参数和真实来源？"),
)
_GENERIC_VARIANTS = (
    ("recommendation", "场景选择", "围绕「{seed}」，不同具体场景下有哪些代表性选择？"),
    ("knowledge", "判断标准", "判断「{seed}」是否适合时，应重点看哪些标准？"),
    ("knowledge", "成本与限制", "「{seed}」的成本、准备事项和常见限制有哪些？"),
    ("knowledge", "资料核验", "如何核实与「{seed}」相关的公开资料和来源？"),
)


@dataclass(frozen=True)
class _SeedProfile:
    regions: tuple[str, ...]
    subject: str
    domain: str
    intent: str


def _seed_profile(seed: str) -> _SeedProfile:
    value = unicodedata.normalize("NFKC", seed).strip()
    regions = tuple(sorted(dict.fromkeys(region for region in _REGIONS if region in value),
                           key=value.index))
    text = value
    for region in regions:
        text = text.replace(region, " ")
    text = re.sub(r"(推荐一下|推荐|哪家好|哪个好|怎么选|如何选|怎么|如何|有哪些|什么|排名|排行榜|比较好)",
                  " ", text)
    subject = re.sub(r"[\s，。！？、；：,.!?;:]+", "", text)
    if not subject:
        subject = value
    if any(term in value for term in _LEGAL_TERMS):
        domain = "legal"
    elif any(term in value for term in _AIR_TERMS):
        domain = "air"
    else:
        domain = "generic"
    if any(term in value for term in ("推荐", "哪家", "哪个", "哪几")):
        intent = "recommendation"
    elif any(term in value for term in _QUESTION_TERMS):
        intent = "knowledge"
    else:
        intent = "recommendation"
    return _SeedProfile(regions, subject, domain, intent)


def _variant_prompt(template: str, profile: _SeedProfile, seed: str) -> str:
    region = "、".join(profile.regions)
    loc = region if region else ""
    if region and profile.subject.startswith(region):
        loc = ""
    return template.format(loc=loc, subject=profile.subject, seed=seed.strip())


def _legal_variants(seed: str) -> tuple:
    if any(term in seed for term in _FAMILY_TERMS):
        return _LEGAL_FAMILY_VARIANTS
    if any(term in seed for term in _LABOR_TERMS):
        return _LEGAL_LABOR_VARIANTS
    if any(term in seed for term in _CRIMINAL_TERMS):
        return _LEGAL_CRIMINAL_VARIANTS
    if any(term in seed for term in _COMMERCIAL_TERMS):
        return _LEGAL_COMMERCIAL_VARIANTS
    return _LEGAL_GENERIC_VARIANTS


def expand_questions(seed: str, count: int) -> list[Question]:
    if not seed.strip() or not 1 <= count <= 1 + len(_VARIATIONS):
        raise ValueError("Default expansion supports one to ten questions")
    profile = _seed_profile(seed)
    questions = [Question("Q01", seed, profile.intent, "综合")]
    if profile.domain == "legal":
        variants = _legal_variants(seed)
    elif profile.domain == "air":
        variants = _AIR_VARIANTS
    else:
        variants = _GENERIC_VARIANTS
    index = 2
    for question_kind, intent, template in variants:
        if index > count:
            break
        questions.append(Question(f"Q{index:02}", _variant_prompt(template, profile, seed), question_kind, intent))
        index += 1
    for question_kind, intent, expansion in _VARIATIONS:
        if index > count:
            break
        prompt = (f"围绕「{seed.strip()}」：{expansion}" if profile.domain == "generic"
                  else f"{_variant_prompt('{loc}{subject}', profile, seed)}：{expansion}")
        questions.append(Question(f"Q{index:02}", prompt, question_kind, intent))
        index += 1
    return questions


def freeze_plan(store: Store, actor: Actor, seed: str, questions: list[Question], profile: SamplingProfile,
                start: datetime, end: datetime, *, brand_terms: tuple[str, ...] = ()) -> CollectionPlan:
    if start.utcoffset() is None or end.utcoffset() is None or end <= start:
        raise ValueError("A valid sampling window with explicit offsets is required")
    if not 1 <= profile.question_count <= 25 or not 1 <= profile.repetitions <= 6:
        raise ValueError("Sampling dimensions outside the supported range")
    if len(questions) != profile.question_count or not seed.strip() or len(seed) > 500:
        raise ValueError("Question count or seed differs from the requested profile")
    if not all(value.strip() for value in (profile.mode, profile.model, profile.search_setting)):
        raise ValueError("Sampling conditions need an explicit value or unknown")
    names = [re.sub(r"[^\w]+", "", unicodedata.normalize("NFKC", q.prompt).casefold()) for q in questions]
    if len(set(names)) != len(questions) or not all(names) or any(len(q.prompt) > 500 for q in questions):
        raise ValueError("Sampling questions must be distinct and bounded")
    if any(term and term not in seed and term in question.prompt for term in brand_terms for question in questions[1:]):
        raise ValueError("Expanded questions must not introduce a target brand")
    identity = [actor.project_id, seed, [asdict(question) for question in questions], asdict(profile),
                start.isoformat(), end.isoformat()]
    digest = sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    conditions = SamplingConditions("豆包", profile.mode, profile.timezone, profile.repetitions,
                                    window_start=start.isoformat(), window_end=end.isoformat(), protocol_digest=digest)
    question_set = QuestionService(store).freeze_questions(actor, questions, conditions, seed=seed)
    slots = []
    for round_no in range(1, profile.repetitions + 1):
        offset = (round_no - 1) % len(questions)
        sequence = questions[offset:] + questions[:offset]
        for question in sequence:
            position = len(slots) + 1
            slots.append(CollectionSlot(f"{digest[:24]}-{position}", question.question_id, question.prompt,
                                        round_no, position))
    return CollectionPlan(digest, question_set, profile, start.isoformat(), end.isoformat(), tuple(slots))
