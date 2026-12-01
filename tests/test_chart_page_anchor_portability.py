"""Page fragments remain portable to GitHub heading anchors."""

from __future__ import annotations

import re
import unittest

from test_chart_page import _headings, _page


def _github_like_heading_id(text: str) -> str:
    """Derive the GitHub-like slug without using the renderer's helper."""

    slug = re.sub(r"[^A-Za-z0-9 -]", "", text.strip()).lower()
    return re.sub(r"\s+", "-", slug)


class ChartPageAnchorPortabilityTest(unittest.TestCase):
    def test_every_fragment_resolves_to_one_ascii_heading_and_portable_id(self) -> None:
        page = _page()
        headings = _headings(page)
        targets = re.findall(r"\]\(#([^)]*)\)", page)
        self.assertTrue(targets)

        slug_counts: dict[str, int] = {}
        heading_ids: list[tuple[str, str]] = []
        for _level, text in headings:
            slug = _github_like_heading_id(text)
            count = slug_counts.get(slug, 0)
            slug_counts[slug] = count + 1
            heading_ids.append((text, slug if count == 0 else f"{slug}-{count}"))

        for target in targets:
            with self.subTest(target=target):
                self.assertRegex(target, r"\A[a-z0-9-]+\Z")
                matches = [text for text, slug in heading_ids if slug == target]
                self.assertEqual(len(matches), 1, target)
                self.assertRegex(matches[0], r"\A[A-Za-z0-9 -]+\Z")


if __name__ == "__main__":
    unittest.main()
