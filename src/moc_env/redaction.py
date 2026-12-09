"""Keyed pseudonym redaction for reports that leave the workstation.

The scrubber works on rendered text. Reports embed identifiers in table cells,
links, URLs, and free-text notes, so filtering individual fields would miss
occurrences that a reader can still see.

Tokens are deterministic for a given key and identifier. That keeps repeated
publications diffable while hiding the underlying value. The key must have at
least 16 bytes and should come from ``openssl rand -hex 32``.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

DEFAULT_KEY_ENV = "MOC_ENV_REDACTION_KEY"
REQUIRE_ENV = "MOC_ENV_REQUIRE_REDACTION"
MIN_KEY_BYTES = 16
TOKEN_HEX_CHARS = 10

# Report data keys whose string values carry hardware identity. Host names that
# encode a role and ordinal (control-0, gpu-2) are deliberately absent so the
# published report keeps its structure. ``capture_user`` and ``api_host`` name
# the identity that took a live snapshot and the cluster API hostname; only the
# verify-live report's sensitive-terms carrier uses those keys.
SENSITIVE_KEYS = frozenset(
    {
        "node_name",
        "serial",
        "serial_number",
        "hardware_serial",
        "bmc_hostname",
        "capture_user",
        "api_host",
    }
)


class RedactionError(ValueError):
    """Raised when redaction cannot run safely."""


@dataclass(frozen=True)
class Finding:
    """One raw identifier found in rendered output."""

    kind: str
    value: str
    start: int

    def location(self, text: str) -> tuple[int, int]:
        line = text.count("\n", 0, self.start) + 1
        column = self.start - text.rfind("\n", 0, self.start)
        return line, column


_MAC_COLON = re.compile(
    r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f])"
)
_MAC_HYPHEN = re.compile(
    r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}-){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f])"
)
_MAC_DOTTED = re.compile(
    r"(?<![0-9A-Fa-f.])(?:[0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}(?![0-9A-Fa-f.])"
)
_IPV4 = re.compile(
    r"(?<!\w)(?<!\d\.)(?:\d{1,3}\.){3}\d{1,3}(?!\w)(?!\.\d)"
)
_IPV6_EMBEDDED = re.compile(
    r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,6}(?:\d{1,3}\.){3}\d{1,3}(?![\w.])"
)
_IPV6 = re.compile(
    r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}"
    r"(?:%[\w.-]+)?(?![\w:])(?!\.\d)"
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_PLACEHOLDER_UUID = re.compile(
    r"^(?:0{8}-0{4}-0{4}-0{4}-0{12}|1{8}-1{4}-1{4}-1{4}-1{12})$"
)
_PHONE = re.compile(
    r"(?<!\d)(?:\+?1[-. ]?)?\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}(?!\d)"
)
_HOME_PATH = re.compile(r"/Users/([A-Za-z0-9_.-]+)(?![:\w.-])")


def load_key(
    *,
    key_file: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> bytes:
    """Load and validate a redaction key.

    A value that looks like hexadecimal is decoded. Anything else is used as
    UTF-8 bytes. Short keys are rejected because token collision resistance
    relies on key entropy.
    """

    environment = os.environ if environ is None else environ
    if key_file is not None:
        try:
            raw = Path(key_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RedactionError(f"could not read redaction key file {key_file}: {exc}") from exc
    else:
        raw = environment.get(DEFAULT_KEY_ENV, "").strip()
    if not raw:
        raise RedactionError(
            f"redaction needs a key; set {DEFAULT_KEY_ENV} or pass --redact-key-file "
            "(generate one with: openssl rand -hex 32)"
        )
    if len(raw) >= 32 and len(raw) % 2 == 0 and re.fullmatch(r"[0-9A-Fa-f]+", raw):
        key = bytes.fromhex(raw)
    else:
        key = raw.encode("utf-8")
    if len(key) < MIN_KEY_BYTES:
        raise RedactionError(
            f"redaction key must be at least {MIN_KEY_BYTES} bytes; "
            "generate one with: openssl rand -hex 32"
        )
    return key


def key_fingerprint(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:10]


def canonical_mac(value: str) -> str:
    return re.sub(r"[^0-9A-Fa-f]", "", value).lower()


def _canonical_phone(value: str) -> str:
    return re.sub(r"\D", "", value)


def _token(key: bytes, kind: str, value: str) -> str:
    digest = hmac.new(
        key, f"{kind}\x00{value}".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{kind}:{digest[:TOKEN_HEX_CHARS]}"


@dataclass(frozen=True)
class Redactor:
    """Replace identifiers with deterministic, keyed tokens."""

    key: bytes
    terms: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if len(self.key) < MIN_KEY_BYTES:
            raise RedactionError(
                f"redaction key must be at least {MIN_KEY_BYTES} bytes"
            )
        cleaned = {
            term.strip()
            for term in self.terms
            if isinstance(term, str) and len(term.strip()) >= 4
        }
        object.__setattr__(
            self, "terms", tuple(sorted(cleaned, key=len, reverse=True))
        )

    @property
    def fingerprint(self) -> str:
        return key_fingerprint(self.key)

    def token(self, kind: str, value: str) -> str:
        return _token(self.key, kind, value)

    def redact(self, text: str) -> str:
        """Return *text* with recognized identifiers replaced by tokens."""

        for term in self.terms:
            text = text.replace(term, self.token("host", term))
        text = _MAC_COLON.sub(lambda match: self.token("mac", canonical_mac(match.group(0))), text)
        text = _MAC_HYPHEN.sub(lambda match: self.token("mac", canonical_mac(match.group(0))), text)
        text = _MAC_DOTTED.sub(lambda match: self.token("mac", canonical_mac(match.group(0))), text)
        text = _IPV6_EMBEDDED.sub(self._redact_ipv6, text)
        text = _IPV6.sub(self._redact_ipv6, text)
        text = _IPV4.sub(self._redact_ipv4, text)
        text = _EMAIL.sub(lambda match: self.token("email", match.group(0).lower()), text)
        text = _UUID.sub(self._redact_uuid, text)
        text = _PHONE.sub(
            lambda match: self.token("phone", _canonical_phone(match.group(0))), text
        )
        text = _HOME_PATH.sub(
            lambda match: f"/Users/{self.token('user', match.group(1))}", text
        )
        return text

    def _redact_ipv4(self, match: re.Match[str]) -> str:
        value = match.group(0)
        parts = value.split(".")
        if any(not part.isdigit() or int(part) > 255 for part in parts):
            return value
        canonical = ".".join(str(int(part)) for part in parts)
        address = ipaddress.IPv4Address(canonical)
        if address.is_loopback or address.is_unspecified:
            return value
        return self.token("ip", canonical)

    def _redact_ipv6(self, match: re.Match[str]) -> str:
        value = match.group(0)
        address, _, _zone = value.partition("%")
        try:
            parsed = ipaddress.IPv6Address(address)
        except ValueError:
            return value
        # IPv4-mapped addresses (::ffff:127.0.0.1) report is_loopback False, so
        # check the embedded IPv4 address too.
        mapped = parsed.ipv4_mapped
        if mapped is not None:
            if mapped.is_loopback or mapped.is_unspecified:
                return value
        elif parsed.is_loopback or parsed.is_unspecified:
            return value
        return self.token("ip", str(parsed))

    def _redact_uuid(self, match: re.Match[str]) -> str:
        value = match.group(0)
        if _PLACEHOLDER_UUID.match(value):
            return value
        return self.token("uuid", value.lower())


def collect_sensitive_terms(
    value: Any,
    *,
    keys: Iterable[str] = SENSITIVE_KEYS,
) -> tuple[str, ...]:
    """Collect string values whose keys identify hardware in report data."""

    wanted = frozenset(keys)
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, item in node.items():
                if (
                    isinstance(key, str)
                    and key in wanted
                    and isinstance(item, str)
                    and len(item.strip()) >= 4
                ):
                    found.add(item.strip())
                walk(item)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    walk(value)
    return tuple(sorted(found))


def find_identifiers(
    text: str,
    *,
    terms: Sequence[str] = (),
) -> list[Finding]:
    """Return raw identifiers that a published report must not contain."""

    findings: list[Finding] = []
    for term in sorted({term for term in terms if term and len(term) >= 4}, key=len, reverse=True):
        start = text.find(term)
        while start != -1:
            findings.append(Finding("host", term, start))
            start = text.find(term, start + len(term))

    def scan(pattern: re.Pattern[str], kind: str, validate=None) -> None:
        for match in pattern.finditer(text):
            value = match.group(0)
            if validate is not None and not validate(value):
                continue
            findings.append(Finding(kind, value, match.start()))

    def valid_ipv4(value: str) -> bool:
        parts = value.split(".")
        if not all(part.isdigit() and int(part) <= 255 for part in parts):
            return False
        address = ipaddress.IPv4Address(".".join(str(int(part)) for part in parts))
        return not (address.is_loopback or address.is_unspecified)

    def valid_ipv6(value: str) -> bool:
        try:
            address = ipaddress.IPv6Address(value.partition("%")[0])
        except ValueError:
            return False
        mapped = address.ipv4_mapped
        if mapped is not None:
            return not (mapped.is_loopback or mapped.is_unspecified)
        return not (address.is_loopback or address.is_unspecified)

    def valid_uuid(value: str) -> bool:
        return not _PLACEHOLDER_UUID.match(value)

    scan(_MAC_COLON, "mac")
    scan(_MAC_HYPHEN, "mac")
    scan(_MAC_DOTTED, "mac")
    scan(_IPV6_EMBEDDED, "ip", valid_ipv6)
    scan(_IPV6, "ip", valid_ipv6)
    scan(_IPV4, "ip", valid_ipv4)
    scan(_EMAIL, "email")
    scan(_UUID, "uuid", valid_uuid)
    scan(_PHONE, "phone")
    scan(_HOME_PATH, "user")
    findings.sort(key=lambda finding: finding.start)
    return findings


def mark_redacted(text: str, fmt: str, fingerprint: str) -> str:
    """Add a redaction marker in a format-appropriate place."""

    marker = f"Redacted for publication; identifiers are stable pseudonyms (key {fingerprint})."
    if fmt == "json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return text
        if not isinstance(data, dict):
            return text
        data["redaction"] = {
            "mode": "keyed-pseudonyms",
            "key_fingerprint": fingerprint,
        }
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if marker in text:
        return text
    if fmt == "markdown":
        return text.rstrip("\n") + f"\n\n---\n\n_{marker}_\n"
    if fmt in {"yaml", "yml"}:
        return text.rstrip("\n") + f"\n\n# {marker}\n"
    return text.rstrip("\n") + f"\n\n[{marker}]\n"
