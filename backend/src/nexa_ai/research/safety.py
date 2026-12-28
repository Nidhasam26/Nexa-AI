"""SSRF defense, URL validation, and HTML text sanitization for NEXA-AI research."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Callable, Sequence
from html.parser import HTMLParser
from typing import Final
from urllib.parse import parse_qsl, urlencode, urlparse, urlunsplit

from nexa_ai.core.exceptions import ValidationError
from nexa_ai.core.text import sanitize_prompt_text as _sanitize_text

MAX_URL_LENGTH: Final[int] = 1024
MAX_REDIRECTS: Final[int] = 2
MAX_FETCH_BYTES: Final[int] = 512 * 1024

_URL_IN_TEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"https?://[^\s<>\"'\]`]+",
    re.IGNORECASE,
)

DnsResolver = Callable[[str], Sequence[str]]


class _SafeHtmlTextExtractor(HTMLParser):
    """Lightweight stdlib HTML-to-text & title extractor skipping script/style blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in {"script", "style", "noscript", "svg"}:
            self._skip_depth += 1
        elif lower == "title" and self._skip_depth == 0:
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"script", "style", "noscript", "svg"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self.text_parts.append(data)


def default_dns_resolver(hostname: str) -> tuple[str, ...]:
    """Resolve ``hostname`` to unique IP address strings via OS DNS."""
    infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    ips: list[str] = []
    seen: set[str] = set()
    for _family, _type, _proto, _canon, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        if raw_ip not in seen:
            seen.add(raw_ip)
            ips.append(raw_ip)
    return tuple(ips)


def _looks_like_obfuscated_ipv4(host: str) -> bool:
    """Reject non-canonical IPv4 forms (short 127.1, integer 2130706433, octal/hex)."""
    parts = host.split(".")
    if len(parts) > 4 or not parts:
        return False
    return all(
        bool(part)
        and (
            part.isdigit()
            or part.lower().startswith(("0x", "0o", "0b"))
        )
        for part in parts
    )


def _extract_embedded_ipv4(addr: ipaddress.IPv6Address) -> tuple[ipaddress.IPv4Address, ...]:
    """Return any embedded IPv4 addresses (mapped, 6to4, Teredo, or NAT64)."""
    embedded: list[ipaddress.IPv4Address] = []
    if addr.ipv4_mapped is not None:
        embedded.append(addr.ipv4_mapped)
    if addr.sixtofour is not None:
        embedded.append(addr.sixtofour)
    if addr.teredo is not None:
        embedded.extend(addr.teredo)
    nat64_well_known = ipaddress.IPv6Network("64:ff9b::/96")
    nat64_local = ipaddress.IPv6Network("64:ff9b:1::/48")
    if addr in nat64_well_known or addr in nat64_local:
        embedded.append(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
    return tuple(embedded)


def _is_forbidden_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    if isinstance(addr, ipaddress.IPv6Address):
        for embedded_v4 in _extract_embedded_ipv4(addr):
            if _is_forbidden_ip(str(embedded_v4)):
                return True
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    )


def resolve_and_validate_public_url(
    raw_url: str,
    *,
    dns_resolver: DnsResolver = default_dns_resolver,
    allow_dns: bool = True,
) -> tuple[str, tuple[str, ...]]:
    """Validate an external HTTP/HTTPS URL and return ``(clean_url, validated_ips)``."""
    candidate = raw_url.strip()
    if not candidate or len(candidate) > MAX_URL_LENGTH:
        raise ValidationError(
            "Research URL must be non-empty and under 1024 characters.",
            error_code="invalid_research_url",
        )
    if any(
        ord(ch) < 32 or ord(ch) == 127 or ch.isspace() or ch in "<>\"'`"
        for ch in candidate
    ):
        raise ValidationError(
            "Control characters, whitespace, and HTML/quote delimiters are forbidden in URLs.",
            error_code="invalid_research_url",
        )

    parsed = urlparse(candidate)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValidationError(
            "Only http:// and https:// URLs are permitted for research.",
            error_code="unsafe_url_scheme",
        )
    if parsed.username or parsed.password:
        raise ValidationError(
            "Embedded URL credentials are forbidden.",
            error_code="invalid_research_url",
        )
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if (
        not host
        or host in {"localhost", "metadata.google.internal"}
        or host.endswith((".local", ".localhost"))
    ):
        raise ValidationError(
            "Target hostname is restricted and cannot be fetched.",
            error_code="ssrf_blocked",
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValidationError(
            "Research URL contains an invalid port.",
            error_code="invalid_research_url",
        ) from exc
    if port is not None and port not in {80, 443}:
        raise ValidationError(
            "Only standard HTTP/HTTPS ports (80/443) are allowed.",
            error_code="ssrf_blocked",
        )

    # Check literal IPs (and obfuscated non-canonical IPv4 forms) before DNS resolution.
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if _looks_like_obfuscated_ipv4(host):
            raise ValidationError(
                "Non-canonical numeric IPv4 hostnames are forbidden.",
                error_code="ssrf_blocked",
            ) from None
        if not allow_dns:
            return candidate, ()
        try:
            resolved_ips = tuple(dns_resolver(host))
        except OSError as exc:
            raise ValidationError(
                "Unable to resolve target hostname safely.",
                error_code="dns_resolution_failed",
            ) from exc
        if not resolved_ips:
            raise ValidationError(
                "Target hostname did not resolve to any valid IP address.",
                error_code="dns_resolution_failed",
            ) from None
        for resolved_ip in resolved_ips:
            if _is_forbidden_ip(resolved_ip):
                raise ValidationError(
                    "Resolved target IP address belongs to a private or restricted network.",
                    error_code="ssrf_blocked",
                ) from None
        return candidate, resolved_ips

    if _is_forbidden_ip(host):
        raise ValidationError(
            "Target IP address belongs to a private or restricted network.",
            error_code="ssrf_blocked",
        )
    return candidate, (host,)


def validate_public_research_url(
    raw_url: str,
    *,
    dns_resolver: DnsResolver = default_dns_resolver,
) -> str:
    """Validate an external HTTP/HTTPS URL and reject loopback, private, link-local, or DNS SSRF."""
    clean_url, _resolved_ips = resolve_and_validate_public_url(
        raw_url,
        dns_resolver=dns_resolver,
    )
    return clean_url


async def async_resolve_and_validate_public_url(
    raw_url: str,
    *,
    dns_resolver: DnsResolver = default_dns_resolver,
    timeout_seconds: float = 3.0,
) -> tuple[str, tuple[str, ...]]:
    """Run SSRF validation + DNS lookup off the asyncio event loop with bounded timeout."""
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                resolve_and_validate_public_url,
                raw_url,
                dns_resolver=dns_resolver,
            ),
            timeout=max(0.2, float(timeout_seconds)),
        )
    except TimeoutError as exc:
        raise ValidationError(
            "DNS resolution timed out for target hostname.",
            error_code="dns_resolution_failed",
        ) from exc


def extract_urls_from_text(text: str, *, max_urls: int = 3) -> tuple[str, ...]:
    """Extract unique candidate HTTP/HTTPS URLs from user input."""
    found: list[str] = []
    seen: set[str] = set()
    for match in _URL_IN_TEXT_RE.findall(text):
        cleaned = match.rstrip(".,;:!?\"'")
        while cleaned.endswith(")") and cleaned.count(")") > cleaned.count("("):
            cleaned = cleaned[:-1].rstrip(".,;:!?\"'")
        cleaned = cleaned.rstrip(".,;:!?\"'")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            found.append(cleaned)
            if len(found) >= max_urls:
                break
    return tuple(found)


_TRACKING_QUERY_PARAMS: Final[frozenset[str]] = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
    }
)


def canonicalize_research_url(raw_url: str) -> str:
    """Normalize HTTP/HTTPS URL for duplicate detection (strip tracking params/fragment)."""
    parsed = urlparse(raw_url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    try:
        parsed_port = parsed.port
    except ValueError:
        parsed_port = None
    port_part = f":{parsed_port}" if parsed_port not in {None, 80, 443} else ""
    netloc = f"{host}{port_part}"
    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    kept_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_QUERY_PARAMS
    ]
    return urlunsplit((scheme, netloc, path, urlencode(kept_query), ""))


def extract_clean_text_from_html(
    body: str,
    *,
    content_type: str | None = None,
    max_title_chars: int = 160,
    max_excerpt_chars: int = 800,
) -> tuple[str | None, str]:
    """Convert raw HTML/text payloads into sanitized title + bounded plain text."""
    bounded_body = body[:MAX_FETCH_BYTES]
    ctype = (content_type or "").lower()
    head_sample = bounded_body[:2048].lower()
    looks_like_html = "html" in ctype or any(
        tag in head_sample
        for tag in ("<!doctype", "<html", "<head", "<body", "<script", "<div", "<p>")
    )
    if looks_like_html:
        try:
            parser = _SafeHtmlTextExtractor()
            parser.feed(bounded_body)
            parser.close()
            raw_title = " ".join(parser.title_parts)
            raw_text = " ".join(parser.text_parts)
            clean_title = (
                _sanitize_text(raw_title, max_chars=max_title_chars)
                if raw_title.strip()
                else None
            )
            clean_excerpt = _sanitize_text(raw_text, max_chars=max_excerpt_chars)
            return (clean_title or None), clean_excerpt
        except Exception:
            pass

    clean_excerpt = _sanitize_text(bounded_body, max_chars=max_excerpt_chars)
    return None, clean_excerpt


__all__ = [
    "MAX_FETCH_BYTES",
    "MAX_REDIRECTS",
    "MAX_URL_LENGTH",
    "DnsResolver",
    "async_resolve_and_validate_public_url",
    "canonicalize_research_url",
    "default_dns_resolver",
    "extract_clean_text_from_html",
    "extract_urls_from_text",
    "resolve_and_validate_public_url",
    "validate_public_research_url",
]
