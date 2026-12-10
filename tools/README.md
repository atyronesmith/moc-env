# Helper tools

## `check_pii.py`

Fail when tracked files contain personal identifiers. Run by `make check`.

```sh
uv run --locked python tools/check_pii.py
```

## `generate_sample_reports.py`

Regenerate the offline `example-env` samples under `docs/samples/` from
synthetic fixtures. Run with `make sample-reports`.

## `generate_report_fixtures.py`

Regenerate the rendered-report fixtures under `tests/fixtures/` after an
intentional renderer change. Review the diff before committing.
