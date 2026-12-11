"""DNS name validation shared by the live identity check and `dns-check`."""

from __future__ import annotations

import re
from typing import Any

LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def valid_dns_name(value: Any) -> str | None:
    """The lower-cased name without a trailing dot, or None when it is not a plain host name."""
    if not isinstance(value, str):
        return None
    name = value.removesuffix(".").lower()
    if not name or len(name) > 253:
        return None
    return name if all(LABEL.fullmatch(part) for part in name.split(".")) else None
