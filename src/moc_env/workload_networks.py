"""Extract workload network declarations without inferring names or routes."""

from __future__ import annotations

from collections.abc import Iterator
import json
import re
from typing import Any


ESI_NETWORKS_PATH = "infra/networks.tf"


def parse_documented_vlans(markdown: str) -> dict[str, dict[str, Any]]:
    """Read only Network Name / VLAN ID / CIDR tables in the hardware doc."""

    lines = [line.strip() for line in markdown.splitlines()]
    networks: dict[str, dict[str, Any]] = {}
    for index, header in enumerate(lines[:-1]):
        if "|" not in header:
            continue
        columns = [cell.strip() for cell in header.strip("|").split("|")]
        if not all(name in columns for name in ("Network Name", "VLAN ID", "CIDR")):
            continue
        indices = [columns.index(name) for name in ("Network Name", "VLAN ID", "CIDR")]
        separator = lines[index + 1].strip("|").split("|")
        if len(separator) != len(columns) or not all(
            re.fullmatch(r":?-+:?", cell.strip()) for cell in separator
        ):
            continue
        for row in lines[index + 2 :]:
            if "|" not in row:
                break
            cells = [cell.strip() for cell in row.strip("|").split("|")]
            if max(indices) >= len(cells):
                continue
            name, vlan_id, cidr = (cells[position] for position in indices)
            if name and vlan_id.isdecimal() and cidr:
                networks[name.upper().replace(" ", "-")] = {
                    "id": int(vlan_id), "cidr": cidr,
                }
    return networks


_HCL_TOKENS = re.compile(
    r'"(?:\\.|[^"\\])*"|\#[^\n]*|//[^\n]*|/\*.*?\*/|[\w-]+|[^\s]',
    re.DOTALL,
)


def _hcl_items(tokens: list[str]) -> Iterator[tuple[str, str | list[str]]]:
    """Yield direct literal strings/objects only, skipping nested expressions."""

    depth = 0
    for index, token in enumerate(tokens):
        if depth == 0 and re.fullmatch(r'"(?:\\.|[^"\\])*"|[\w-]+', token):
            value_index = index + 1
            if value_index < len(tokens) and tokens[value_index] == "=":
                value_index += 1
            if value_index < len(tokens):
                value = tokens[value_index]
                name = json.loads(token) if token.startswith('"') else token
                if value == "{":
                    nesting = 1
                    for end in range(value_index + 1, len(tokens)):
                        nesting += (tokens[end] == "{") - (tokens[end] == "}")
                        if nesting == 0:
                            yield name, tokens[value_index + 1 : end]
                            break
                elif value.startswith('"') and tokens[index + 1] == "=":
                    yield name, json.loads(value)
        if token in ("{", "[", "("):
            depth += 1
        elif token in ("}", "]", ")"):
            depth -= 1


def parse_esi_networks(text: str) -> dict[str, str]:
    """Read each locals.networks entry's own literal cidr, never extra_routes."""

    tokens = [
        token for token in _HCL_TOKENS.findall(text)
        if not token.startswith(("#", "//", "/*"))
    ]
    networks: dict[str, str] = {}
    try:
        for block, body in _hcl_items(tokens):
            if block != "locals" or not isinstance(body, list):
                continue
            for key, entries in _hcl_items(body):
                if key != "networks" or not isinstance(entries, list):
                    continue
                for name, attributes in _hcl_items(entries):
                    if not isinstance(attributes, list):
                        continue
                    cidr = dict(_hcl_items(attributes)).get("cidr")
                    if isinstance(cidr, str):
                        networks[name] = cidr
    except (ValueError, IndexError):
        return {}
    return networks
