"""Value comparison shared by chart-override and chart-value reports."""

from __future__ import annotations

from typing import Any


def values_equal(left: Any, right: Any) -> bool:
    """Compare chart values without Python's ``True == 1`` equivalence.

    A default of ``1`` restated as ``true`` is a type change a reader needs to
    see, so booleans only match booleans. Containers are compared element-wise
    so nested values keep the same rule.
    """

    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            values_equal(a, b) for a, b in zip(left, right)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            values_equal(left[key], right[key]) for key in left
        )
    return left == right
