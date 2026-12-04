# Helper tools

## `check_public_reports.py`

Fail when rendered public reports contain operator commands.

```sh
uv run --locked python tools/check_public_reports.py site
```

Published reports describe repository configuration. Values files and chart
notes sometimes include runbook steps such as `oc get pvc` or
`kubectl apply`; those belong in an operator runbook, not on the public site.
The tool rejects `oc`, `kubectl`, and `openshift-install` command lines and
exits `1` when it finds one. Run it alongside `check_redaction.py` before
deploying Pages.

## `check_redaction.py`

Fail when rendered reports still contain raw identifiers.

```sh
uv run --locked python tools/check_redaction.py site
```

The tool scans Markdown, text, JSON, YAML, CSV, and HTML files for IPv4 and
IPv6 addresses, MAC addresses, email addresses, phone numbers, non-placeholder
UUIDs, and macOS home paths. Pass `--term VALUE` to fail on additional literal
identifiers such as hardware node names. Exit code `1` means at least one raw
identifier was found; `0` means the scanned files are clean.

Publishing jobs should run this against the rendered site after generating
reports with `--redact` and `MOC_ENV_REQUIRE_REDACTION=1`.

## `md2html.sh`

Render a Markdown file as a standalone HTML page using GitHub Markdown styling.

```sh
tools/md2html.sh [INPUT] [OUTPUT] [TITLE]
```

Defaults:

- `INPUT`: `reports/chart-values.md`
- `OUTPUT`: `reports/chart-values.html`
- `TITLE`: `Chart Configuration Reference`

The script:

- uses `pandoc`;
- downloads `github-markdown-css` once into `.cache/github-markdown.css`;
- wraps the rendered body in `<article class="markdown-body">`;
- embeds the stylesheet in the standalone HTML output;
- follows the browser’s light or dark theme;
- centers the document in a 978-pixel reading area, similar to GitHub’s
  rendered Gist view;
- lets wide tables scroll horizontally with a visible custom scrollbar,
  matching GitHub’s rendered Gist behavior;
- uses the upstream GitHub Markdown stylesheet for typography, with only a
  small page-level wrapper stylesheet for width and theme.
