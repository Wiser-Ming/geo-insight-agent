from dataclasses import dataclass


@dataclass(frozen=True)
class AnchoredReason:
    entity: str
    text: str
    start: int
    end: int
    reference_ordinals: tuple[int, ...]
    fact_state: str


def bind_reason(answer: str, entity: str, quote: str, ordinals: tuple[int, ...] = (),
                *, start: int | None = None) -> AnchoredReason:
    if not entity.strip() or not quote.strip():
        raise ValueError("The linked entity and original reason text are required")
    if any(type(ordinal) is not int or ordinal < 1 for ordinal in ordinals):
        raise ValueError("Reference ordinals must be positive integers")
    location = answer.find(quote) if start is None else start
    if location < 0 or not answer.startswith(quote, location):
        raise ValueError("Reason does not match the original answer")
    if start is None and answer.find(quote, location + 1) >= 0:
        raise ValueError("Repeated original reason needs explicit position")
    return AnchoredReason(entity, quote, location, location + len(quote),
                          tuple(dict.fromkeys(ordinals)), "unverified")
