from hashlib import sha256
import re
import unicodedata


def normalized_name(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


def firm_key(name: str) -> str:
    return "firm:" + sha256(normalized_name(name).encode()).hexdigest()[:24]


def brand_key(name: str) -> str:
    return "brand:" + sha256(normalized_name(name).encode()).hexdigest()[:24]


def entity_key(name: str, kind: str) -> str:
    return firm_key(name) if kind == "firm" else brand_key(name)


def check_entity_key(value: str, kind: str) -> None:
    if re.fullmatch(rf"{kind}:[a-zA-Z0-9_-]{{1,64}}", value) is None:
        raise ValueError("Entity key does not match entity type")
