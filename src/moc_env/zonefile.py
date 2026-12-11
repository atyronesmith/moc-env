"""Parse the resource records of a moc-dns zonefile."""

from __future__ import annotations

import re

RECORD = re.compile(r"^([^;\s]+)\s+(?:\d+\s+)?IN\s+([A-Za-z]+)\s+(\S+)", re.IGNORECASE)


def zone_records(text: str) -> list[tuple[str, str, str]]:
    """(owner, type, data) per record line; trailing dots are dropped, case is kept except the type."""
    records = []
    for line in text.splitlines():
        match = RECORD.match(line)
        if match:
            owner, kind, data = match.groups()
            records.append((owner.rstrip("."), kind.upper(), data.rstrip(".")))
    return records
