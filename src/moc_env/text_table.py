"""Shared bounded-width text table rendering."""

from __future__ import annotations

import re
import textwrap
from collections.abc import Iterable, Sequence
from typing import Any

from .report_fields import plain


def render_text_table(
    headers: Sequence[str],
    rows: Iterable[Any],
    *,
    indent: int = 2,
    max_width: int = 100,
    center_values: frozenset[str] = frozenset(),
    fill_width: bool = False,
    wrap: bool = True,
) -> list[str]:
    """Render a table with wrapped cells and a ruled header; `wrap=False` keeps natural widths."""

    rendered = [[plain(cell) for cell in row] for row in rows]
    column_count = len(headers)
    natural = [
        max([len(headers[index]), *(len(row[index]) for row in rendered)])
        for index in range(column_count)
    ]
    separator_width = 2 * (column_count - 1)
    available = max(column_count * 4, max_width - indent - separator_width)
    if not wrap or sum(natural) <= available:
        widths = natural
        if wrap and fill_width and sum(widths) < available:
            extra = available - sum(widths)
            share, remainder = divmod(extra, column_count)
            widths = [width + share for width in widths]
            for index in range(remainder):
                widths[index] += 1
    else:
        widths = natural[:]
        minimum = [
            min(natural[index], max(4, min(len(headers[index]), 12)))
            for index in range(column_count)
        ]
        excess = sum(widths) - available
        while excess > 0:
            candidates = [
                index for index in range(column_count) if widths[index] > minimum[index]
            ]
            if not candidates:
                break
            widest = max(candidates, key=lambda index: widths[index])
            widths[widest] -= 1
            excess -= 1

    def cell_lines(value: str, width: int) -> list[str]:
        if len(value) <= width:
            return [value]
        breakable_path = False
        tokens: list[str] = []
        for token in value.split(" "):
            if (
                "/" in token
                and "://" not in token
                and re.search(r"[A-Za-z_]", token) is not None
            ):
                tokens.append(token.replace("/", "/ "))
                breakable_path = True
            else:
                tokens.append(token)
        prepared = " ".join(tokens)
        wrapped = textwrap.wrap(
            prepared,
            width=width,
            break_long_words=True,
            break_on_hyphens=False,
        ) or [""]
        if breakable_path:
            return [re.sub(r"/ +(?=\S)", "/", line) for line in wrapped]
        return wrapped

    def render(group: Sequence[str]) -> list[str]:
        lines: list[str] = []
        wrapped = [cell_lines(value, widths[index]) for index, value in enumerate(group)]
        for line_index in range(max(len(cell) for cell in wrapped)):
            cells: list[str] = []
            for index, cell in enumerate(wrapped):
                value = cell[line_index] if line_index < len(cell) else ""
                cells.append(
                    value.center(widths[index])
                    if group[index] in center_values
                    else value.ljust(widths[index])
                )
            lines.append(" " * indent + "  ".join(cells).rstrip())
        return lines

    rule = " " * indent + "  ".join("─" * width for width in widths)
    return [
        *render(headers),
        rule.rstrip(),
        *(line for row in rendered for line in render(row)),
    ]


def append_text_table(
    lines: list[str],
    headers: Sequence[str],
    rows: Iterable[Any],
    **options: Any,
) -> None:
    """Append a table with one blank line before and after it."""

    if lines and lines[-1] != "":
        lines.append("")
    lines.extend(render_text_table(headers, rows, **options))
    lines.append("")
