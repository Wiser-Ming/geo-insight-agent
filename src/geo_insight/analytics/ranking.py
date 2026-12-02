"""Locate the ranking predicate owned by one exact occurrence of an entity."""

import re


PRODUCT_TERMS = ("空气净化器", "净化器", "新风系统", "净水器", "扫地机器人", "吸尘器")
_FORMATTING = r"[ *_\t]*"
_PREDICATE = (
    r"(?P<comma>[，,])?[ *_\t]*(?P<paren>[（(])?[ *_\t]*"
    r"(?:(?:稳居|位列|位居)(?:榜单|榜)?|[在于][^，,；;：:。！？!?\n（）()]{1,12}?)?"
    r"(?P<rank_term>(?:排名第|排名|TOP)[ \t]*(?P<number>\d+)|首位推荐|排名第一|位列第一)"
)
_RANK = re.compile(_FORMATTING + _PREDICATE, re.IGNORECASE)
_BRAND_RANK = re.compile(
    _FORMATTING + "(?:" + "|".join(map(re.escape, PRODUCT_TERMS)) + ")?" + _FORMATTING + _PREDICATE,
    re.IGNORECASE,
)
_CLAUSE_TAIL = re.compile(r"[^，,；;：:。！？!?\n]*")
_REASSIGNED = re.compile(r"的[^，,；;：:。！？!?\n]{0,14}?(?:是|为|有)|由")
_ALTERNATIVE = r"(?:或(?:者|是)?|还是|抑或|\bor\b)"
_ORDINAL = r"(?:第|排名|TOP|\d)"
_RANGE = re.compile(
    r"[~～—–－至到/\-]|、[ \t]*" + _ORDINAL + r"|" + _ALTERNATIVE + r"[ \t]*" + _ORDINAL,
    re.IGNORECASE,
)
_QUESTION_END = re.compile(r"(?:吗|么|嘛|呢|不成)[ *_\t]*$")
_JOIN = r"(?:以及|和|与|及|跟|同|、|\band\b|" + _ALTERNATIVE + r")"
_JOINED_ENTITIES = re.compile(_FORMATTING + r"(?:[，,]|" + _JOIN + r")" + _FORMATTING, re.IGNORECASE)
_JOIN_BEFORE_ENTITY = re.compile(_JOIN + _FORMATTING + r"\Z", re.IGNORECASE)
_JOIN_AFTER_ENTITY = re.compile(_FORMATTING + _JOIN, re.IGNORECASE)
_COMPLETED_RANK = re.compile(
    r"(?:(?:排名第|排名|TOP)[ \t]*\d+[名位]?|首位推荐|排名第一|位列第一)[）)]?" + _FORMATTING + r"\Z",
    re.IGNORECASE,
)
_PREFIX_OWNER = re.compile(
    r"(?:排名第|排名|TOP)[ \t]*(?P<number>\d+)[ \t]*(?:名|位)?的是[ \t\"“「]*", re.IGNORECASE,
)


def rank_anchors(answer: str, mentions) -> list[tuple[str, int, int]]:
    anchors = []
    for mention in mentions:
        quote_at = answer.find(mention.quote) if mention.start is None else mention.start
        name_in_quote = mention.quote.find(mention.name)
        if quote_at >= 0 and name_in_quote >= 0 and answer.startswith(mention.quote, quote_at):
            start = quote_at + name_in_quote
            anchors.append((mention.name, start, start + len(mention.name)))
    return anchors


def _rank_number(token: str | None) -> int | None:
    try:
        result = int(token) if token else 1
    except ValueError:
        return None
    return result if result > 0 else None


def owned_rank(answer: str, name: str, start: int, kind: str, anchors: list[tuple[str, int, int]],
               *, prefix_start: int | None = None) -> tuple[int, int] | None:
    """Return the rank and end of the predicate when the named subject is clear."""
    end = start + len(name)
    leading = answer[:start]
    join = _JOIN_BEFORE_ENTITY.search(leading)
    if join and not _COMPLETED_RANK.search(leading[:join.start()]):
        return None
    if prefix_start is not None and prefix_start < start:
        prefix = _PREFIX_OWNER.fullmatch(answer, prefix_start, start)
        if prefix:
            tail = _CLAUSE_TAIL.match(answer, end)
            rank = _rank_number(prefix["number"])
            is_question = answer[tail.end():tail.end() + 1] in {"?", "？"} or _QUESTION_END.search(tail.group())
            if rank and not _JOIN_AFTER_ENTITY.match(answer, end) and not is_question:
                return rank, end
            return None
    pattern = _BRAND_RANK if kind == "brand" else _RANK
    match = pattern.match(answer, end)
    if match is None:
        return None
    for other_name, other_start, other_end in anchors:
        if end <= other_start < match.start("rank_term"):
            return None
        if (other_name != name and other_end <= start
            and _JOINED_ENTITIES.fullmatch(answer[other_end:start])):
            return None

    tail_match = _CLAUSE_TAIL.match(answer, match.end())
    if answer[tail_match.end():tail_match.end() + 1] in {"?", "？"} or _QUESTION_END.search(tail_match.group()):
        return None
    tail = tail_match.group().strip(" *_\t")
    tail = tail.removeprefix("名").removeprefix("位").lstrip()
    if match["paren"]:
        closing = "）" if match["paren"] == "（" else ")"
        if not tail.startswith(closing):
            return None
        tail = tail[1:].strip(" *_\t")
    if tail and (match["comma"] or _RANGE.match(tail) or _REASSIGNED.search(tail)):
        return None

    rank = _rank_number(match["number"])
    return (rank, match.end()) if rank else None
