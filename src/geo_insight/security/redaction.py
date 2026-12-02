from collections.abc import Mapping, Set
from ipaddress import ip_address
import re
from urllib.parse import urlsplit, urlunsplit

PRIVATE_CHAT = re.compile(r"https?://(?:www\.)?doubao\.com/chat/[^\s<>\"']+", re.IGNORECASE)
_VISIBLE_URL = re.compile(r"https?://[^\s<>\"'，。；）]+", re.IGNORECASE)


def public_reference_url(value: str) -> str:
    if not value or PRIVATE_CHAT.search(value):
        return ""
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in {"https", "http"} or not parts.hostname or parts.username is not None or parts.password is not None:
        return ""
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, "", ""))


def is_public_reference_target(value: object) -> bool:
    if (not isinstance(value, str) or len(value) > 4096 or "\\" in value
            or any(character.isspace() or ord(character) < 32 for character in value)
            or not public_reference_url(value)):
        return False
    host = (urlsplit(value).hostname or "").lower().rstrip(".")
    if host == "doubao.com" or host.endswith(".doubao.com"):
        return False
    try:
        address = ip_address(host)
        return address.is_global and not address.is_multicast and not address.is_reserved
    except ValueError:
        return ("." in host and not host.rsplit(".", 1)[-1].isdigit()
                and not host.endswith((".localhost", ".local", ".internal", ".lan", ".example", ".invalid", ".test")))


def redact_reference_urls(text: str) -> str:
    return _VISIBLE_URL.sub(lambda match: public_reference_url(match.group()) or "[网址已隐藏]", text)


_URL_START = re.compile(r"https?://", re.IGNORECASE)
_CLEAR_SEPARATORS = set(" \t\r\n<>\"，。；：！？、（）")


def _url_end(text: str, start: int) -> int:
    index = start
    while index < len(text):
        character = text[index]
        if character in _CLEAR_SEPARATORS:
            break
        if character in ",;" and (index + 1 == len(text) or text[index + 1].isspace()):
            break
        index += 1
    return index


def public_condition(text: str) -> str:
    """Project a condition string, treating each URL as one opaque value.

    Apostrophes, commas and semicolons inside a URL are kept until whitespace or
    clear punctuation. The whole URL is then normalized without query or fragment;
    text outside clear separators is never re-emitted as a URL remainder.
    """
    parts = []
    position = 0
    while True:
        match = _URL_START.search(text, position)
        if match is None:
            break
        parts.append(text[position:match.start()])
        end = _url_end(text, match.start())
        raw = text[match.start():end]
        parts.append(public_reference_url(raw) or "[网址已隐藏]")
        position = end
    parts.append(text[position:])
    return "".join(parts)


def public_fields(values: Mapping[str, object], allowed: Set[str], *, max_chars: int = 300) -> dict[str, object]:
    clean = {}
    for key, value in values.items():
        if key not in allowed:
            continue
        if isinstance(value, str):
            clean[key] = PRIVATE_CHAT.sub("[私有会话已隐藏]", value)[:max_chars]
        elif value is None or type(value) in {int, bool, float}:
            clean[key] = value
    return clean
