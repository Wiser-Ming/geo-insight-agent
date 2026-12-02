import re

from geo_insight.analytics.extraction import ExtractionCandidate, MentionCandidate
from geo_insight.analytics.ranking import PRODUCT_TERMS, owned_rank, rank_anchors

_SENTENCE = re.compile(r"[^。！？!?\n]+")
_FIRM = re.compile(r"(?<![律师])(?:(?!律师)[\u3400-\u9fffA-Za-z0-9（）()·&.\-]){1,40}?"
                   r"律师事务所(?:（[^）]{1,12}）|\([^)]{1,12}\))?")
_LAWYER = re.compile(r"([\u3400-\u9fff]{1,3})律师")
_BRAND_LATIN = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Za-z0-9&.\-]{1,19})(?![A-Za-z0-9])")
_PRODUCT_LEADING = ("空气净化器", "净化器", "新风系统", "净水器", "扫地机器人", "吸尘器",
                    "可以选", "可以买", "建议选", "建议买", "推荐", "选择", "选用", "使用", "购买",
                    "办公室", "家用", "商用", "卧室", "客厅", "智能", "大型", "小型", "品牌", "型号",
                    "选", "买", "用", "有", "是", "为", "在", "和", "与", "或", "及", "的")
_LEADING = ("不推荐", "推荐一下", "推荐", "建议", "优先", "首选", "可以考虑", "包括", "其中",
            "例如", "比如", "以及", "在", "是", "为", "有", "和", "与")
_LAWYER_STOP = {"离婚", "婚姻", "专业", "资深", "执业", "法律", "刑事", "民事", "劳动", "合同", "公司",
                "事务所", "团队", "咨询", "推荐", "选择", "委托", "聘请", "律师", "代表", "主任",
                "擅长", "主办", "承办", "知名", "优秀", "所有", "频繁换", "授薪", "年轻", "婚家"}
_LAWYER_BAD_START = set("的是所在于有和与及等为对把被这那各每时")
_BRAND_STOP = {"CADR", "CCM", "HEPA", "APP", "TOP", "PM", "AI", "TV", "USB", "LED", "ISO", "GB",
               "PDF", "FAQ", "URL", "HTML", "HTTP", "PPT", "DOC", "XLS", "CSV", "JSON", "API", "SDK",
               "CPU", "GPU", "LCD", "OLED"}
_PRODUCT_STOP = {"办公室", "家用", "商用", "卧室", "客厅", "大户型", "小户型", "智能", "选择", "推荐",
                 "哪些", "什么", "如何", "选购", "品牌", "型号", "大型", "小型", "空气", "净化"}
_NEGATION = re.compile(r"不推荐|不建议|避免|不要|慎选|不靠谱|别选|避雷")
_RECOMMENDATION = re.compile(r"推荐|建议|首选|优先|值得|可以选|可选|选购|选择|可以考虑|不错|靠谱|适合|优势|好评|口碑")
_UNCERTAIN = re.compile(r"是否|待核实|不确定|存疑|未知|尚未|无法确认|核实|疑问")


def _trim_prefix(answer: str, start: int, quote: str) -> tuple[int, str]:
    for prefix in sorted(_LEADING, key=len, reverse=True):
        if quote.startswith(prefix):
            quote = quote[len(prefix):]
            start += len(prefix)
            break
    while quote and quote[0] in "、，,：:；;（）() ":
        quote = quote[1:]
        start += 1
    return start, quote


def _sentence_at(answer: str, start: int) -> str:
    for sentence in _SENTENCE.finditer(answer):
        if sentence.start() <= start < sentence.end():
            return sentence.group()
    return ""


def _clause_at(answer: str, start: int, length: int) -> str:
    marks = "，,；;：:。！？!?\n"
    left = max(answer.rfind(mark, 0, start) for mark in marks) + 1
    rights = [answer.find(mark, start + length) for mark in marks]
    rights = [value for value in rights if value >= 0]
    right = min(rights) if rights else len(answer)
    return answer[left:right]


def _firm_mentions(answer: str) -> list[MentionCandidate]:
    output = []
    for match in _FIRM.finditer(answer):
        start, name = _trim_prefix(answer, match.start(), match.group())
        if name.endswith(("）", ")")):
            opening = max(name.rfind("（"), name.rfind("("))
            suffix = name[opening + 1:-1]
            if opening > 0 and any(token in suffix for token in
                                   ("的", "做", "适合", "推荐", "团队", "介绍", "专业", "婚家", "老牌", "大所", "精品")):
                name = name[:opening]
        if len(name) < 6 or "律师事务所" not in name:
            continue
        if name.startswith(("离婚律师", "婚姻律师")):
            continue
        output.append(MentionCandidate(name, "firm", name, "mention", start=start))
    return output


def _lawyer_mentions(answer: str, firms: list[MentionCandidate]) -> list[MentionCandidate]:
    output = []
    firm_spans = [(firm.start or 0, (firm.start or 0) + len(firm.quote)) for firm in firms]
    for match in _LAWYER.finditer(answer):
        name = match.group(1)
        if (name in _LAWYER_STOP or name.endswith("律师") or name[0] in _LAWYER_BAD_START
                or name.endswith(("的", "地", "得"))
                or any(token in name for token in ("离婚", "婚姻", "问", "要", "换", "选", "找", "请", "适合"))):
            continue
        start = match.start(1)
        end = start + len(match.group(0))
        if any(start < right and end > left for left, right in firm_spans):
            continue
        sentence = _sentence_at(answer, start)
        affiliations = [firm.name for firm in firms
                        if sentence and _sentence_at(answer, firm.start or 0) == sentence]
        output.append(MentionCandidate(
            f"{name}律师", "lawyer", f"{name}律师", "mention", start=start,
            affiliation=affiliations[0] if len(affiliations) == 1 else None,
        ))
    return output


def _chinese_product_brands(answer: str) -> list[MentionCandidate]:
    output = []
    for match in re.finditer("|".join(PRODUCT_TERMS), answer):
        prefix = answer[:match.start()]
        cut = 0
        for term in PRODUCT_TERMS:
            position = prefix.rfind(term)
            if position >= 0:
                cut = max(cut, position + len(term))
        chunk = prefix[cut:]
        chunk = re.split(r"[^\u4e00-\u9fff]", chunk)[-1]
        chunk = chunk.strip("，,、；;：: 或和与及")
        changed = True
        while changed:
            changed = False
            for leading in sorted(_PRODUCT_LEADING, key=len, reverse=True):
                if chunk.startswith(leading):
                    chunk = chunk[len(leading):]
                    changed = True
        if not 2 <= len(chunk) <= 6 or chunk in _PRODUCT_STOP:
            continue
        start = match.start() - len(chunk)
        output.append(MentionCandidate(chunk, "brand", chunk, "mention", start=start))
    return output


def _brand_mentions(answer: str) -> list[MentionCandidate]:
    output = []
    for match in _BRAND_LATIN.finditer(answer):
        name = match.group(1)
        if (name.upper() in _BRAND_STOP or name.upper().startswith(("PM", "HEPA"))
            or re.fullmatch(r"TOP\d+", name, re.IGNORECASE)):
            continue
        output.append(MentionCandidate(name, "brand", name, "mention", start=match.start(1)))
    output.extend(_chinese_product_brands(answer))
    return output


def _stance(answer: str, mention: MentionCandidate,
            anchors: list[tuple[str, int, int]]) -> tuple[str, int | None, str | None]:
    start = mention.start or 0
    clause = _clause_at(answer, start, len(mention.quote))
    sentence = _sentence_at(answer, start)
    if _NEGATION.search(clause):
        return "negated", None, None
    if _UNCERTAIN.search(clause) or ("是否" in sentence and _RECOMMENDATION.search(sentence)):
        return "mention", None, None
    if _RECOMMENDATION.search(clause):
        if "分别" in sentence or "分列" in sentence:
            return "recommended", None, None
        result = owned_rank(answer, mention.name, start, mention.kind, anchors)
        if result:
            rank, end = result
            return "recommended", rank, answer[start:end]
        return "recommended", None, None
    return "mention", None, None


def extract_visible_candidates(answer: str) -> ExtractionCandidate:
    """Stage exact spans for an operator to review when no external model is enabled.

    Only explicit textual mentions are staged. Recommendation/negation is derived from the
    clause containing the span; reasons and source links are left empty unless a reviewer
    anchors them against observed references.
    """
    firms = _firm_mentions(answer)
    lawyers = _lawyer_mentions(answer, firms)
    brands = _brand_mentions(answer)
    raw = [*firms, *lawyers, *brands]
    anchors = rank_anchors(answer, raw)
    mentions = []
    seen = set()
    for mention in raw:
        stance, rank, rank_quote = _stance(answer, mention, anchors)
        key = (mention.kind, mention.start, mention.name)
        if key in seen:
            continue
        seen.add(key)
        mentions.append(MentionCandidate(
            mention.name, mention.kind, mention.quote, stance, rank=rank, rank_quote=rank_quote,
            affiliation=mention.affiliation, start=mention.start,
        ))
    mentions.sort(key=lambda item: item.start or 0)
    return ExtractionCandidate(tuple(mentions[:200]), "partial")
