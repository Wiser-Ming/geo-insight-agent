from collections.abc import Callable
from dataclasses import dataclass
import http.client
import ipaddress
import json
from os import environ
import re
import socket
import ssl
import time
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import urlopen


class ReadDenied(ValueError):
    """An outbound read fell outside the configured policy."""


@dataclass(frozen=True)
class ReadTarget:
    url: str
    host: str
    address: str
    path: str
    scheme: str


@dataclass(frozen=True)
class HttpReply:
    status: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class PublicSnapshot:
    requested_url: str
    final_url: str
    body: bytes
    media_type: str
    status: int
    redirects: tuple[str, ...]


def system_resolve(host: str) -> tuple[str, ...]:
    return tuple(sorted({item[4][0] for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}))


def public_dns_resolve(host: str) -> tuple[str, ...]:
    """Opt-in public DNS for public research on networks using synthetic system DNS."""
    if not re.fullmatch(r'[a-zA-Z0-9.-]{1,253}', host):
        raise ReadDenied('Invalid public DNS query')
    endpoint = 'https://dns.google/resolve?' + urlencode({'name': host, 'type': 'A', 'edns_client_subnet': '0.0.0.0/0'})
    with urlopen(endpoint, timeout=5) as opened:
        body = opened.read(65537)
    if len(body) > 65536:
        raise ReadDenied('DNS response exceeds size limit')
    response = json.loads(body)
    if response.get('Status') != 0 or response.get('TC'):
        raise ReadDenied('Public DNS did not return a complete successful answer')
    answers = tuple(sorted({row['data'] for row in response.get('Answer', []) if row.get('type') == 1}))
    if not answers:
        raise ReadDenied('Public DNS returned no address')
    return answers  # Every answer is still checked by _validate_destination before any connection.


def _validate_destination(url: str, allowed: set[str], resolve: Callable[[str], tuple[str, ...]]) -> ReadTarget:
    if len(url) > 4096 or any(ord(char) < 33 or char == "\\" for char in url):
        raise ReadDenied("Malformed scope URL")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as error:
        raise ReadDenied("Malformed scope URL") from error
    standard = {"https": 443, "http": 80}
    host = parts.hostname
    if not host or parts.scheme not in standard or (port is not None and port != standard[parts.scheme]):
        raise ReadDenied("Only standard HTTP(S) URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise ReadDenied("Credentials are not allowed in source URLs")
    host = host.lower().rstrip(".")
    if not re.fullmatch(r"[a-z0-9.-]+", host) or host not in allowed:
        raise ReadDenied("Destination exceeds selected scope")
    answers = resolve(host)
    if not answers:
        raise ReadDenied("Destination has no public resolution")
    for address in answers:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as error:
            raise ReadDenied("Invalid public network address") from error
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_link_local:
            raise ReadDenied("Destination must resolve solely to public addresses")
    path = urlunsplit(("", "", parts.path or "/", parts.query, ""))
    return ReadTarget(urlunsplit((parts.scheme, host, parts.path, parts.query, "")), host, answers[0], path, parts.scheme)


def pinned_transport(target: ReadTarget, seconds: float, byte_limit: int) -> HttpReply:
    deadline = time.monotonic() + seconds
    tls = target.scheme == "https"
    port = 443 if tls else 80
    family = socket.AF_INET6 if ipaddress.ip_address(target.address).version == 6 else socket.AF_INET
    peer = socket.socket(family, socket.SOCK_STREAM)
    peer.settimeout(seconds)
    connection = http.client.HTTPConnection(target.host, port=port, timeout=seconds)
    try:
        peer.connect((target.address, port))
        if peer.getpeername()[0] != target.address:
            raise ReadDenied("Connected peer does not match validated resolution")
        if tls:
            peer = ssl.create_default_context().wrap_socket(peer, server_hostname=target.host)
        connection.sock = peer
        connection.request("GET", target.path, headers={
            "User-Agent": "GEO-Insight read-only", "Accept": "text/html, text/plain",
            "Accept-Encoding": "identity", "Connection": "close",
        })
        response = connection.getresponse()
        headers = {key.lower(): value for key, value in response.getheaders()}
        if response.status in {301, 302, 303, 307, 308}:
            return HttpReply(response.status, headers, b"")
        if headers.get("content-encoding", "identity").lower() != "identity":
            raise ReadDenied("Compressed source responses are disabled")
        declared = headers.get("content-length")
        if declared and (not declared.isdecimal() or int(declared) > byte_limit):
            raise ReadDenied("Source response exceeds the allowed size")
        chunks = bytearray()
        while len(chunks) <= byte_limit:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Source response deadline elapsed")
            if peer.fileno() >= 0:
                peer.settimeout(remaining)
            chunk = response.read1(min(65536, byte_limit + 1 - len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
        if len(chunks) > byte_limit:
            raise ReadDenied("Source response exceeds the allowed size")
        return HttpReply(response.status, headers, bytes(chunks))
    finally:
        connection.close()
        peer.close()


class PublicReader:
    def __init__(self, resolve=None, transport=pinned_transport) -> None:
        self.resolve = resolve or (public_dns_resolve if environ.get('GEO_PUBLIC_DNS_MODE') == 'public_doh' else system_resolve)
        self.transport = transport

    def fetch(self, url: str, allowed_hosts: set[str], seconds: float) -> PublicSnapshot:
        deadline = time.monotonic() + min(seconds, 15.0)
        current = url
        redirects = []
        for attempt in range(4):
            target = _validate_destination(current, allowed_hosts, self.resolve)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Public source deadline elapsed")
            result = self.transport(target, remaining, 2 * 1024 * 1024)
            if time.monotonic() >= deadline:
                raise TimeoutError("Public source deadline elapsed")
            if result.status in {301, 302, 303, 307, 308}:
                location = result.headers.get("location")
                if not location or attempt == 3:
                    raise ReadDenied("Source redirect limit or missing redirect target")
                next_url = urljoin(current, location)
                if target.scheme == "https" and urlsplit(next_url).scheme != "https":
                    raise ReadDenied("HTTPS downgrade is not allowed")
                redirects.append(target.url)
                current = next_url
                continue
            kind = result.headers.get("content-type", "").split(";", 1)[0].lower().strip()
            if result.status != 200 or kind not in {"text/html", "text/plain", "application/xhtml+xml"}:
                raise ReadDenied("Source has unavailable status or media type")
            if len(result.body) > 2 * 1024 * 1024:
                raise ReadDenied("Source response exceeds the allowed size")
            return PublicSnapshot(url, target.url, result.body, kind, result.status, tuple(redirects))
        raise ReadDenied("Source redirect limit exceeded")
