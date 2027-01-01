#!/usr/bin/env bash
# Build the docs for next.ha-google-home.pages.dev into site/. Needs uv, and
# must run from the repository root.
set -euo pipefail

# The next site differs from a release only in its address and theme
# overrides. Zensical's TOML config has no includes or environment variables,
# so the build edits a copy, and stops if a line has moved.
python3 - <<'PYTHON'
from pathlib import Path

text = Path("zensical.toml").read_text(encoding="utf-8")
for old, new in [
    ('site_url = "https://ha-google-home.pages.dev/"\n', 'site_url = "https://next.ha-google-home.pages.dev/"\n'),
    ("[project.theme]\n", '[project.theme]\ncustom_dir = "overrides/next"\n'),
]:
    if text.count(old) != 1:
        raise SystemExit(f"zensical.toml must contain {old!r} exactly once")
    text = text.replace(old, new)
Path("zensical-next.toml").write_text(text, encoding="utf-8")
PYTHON

uv run --only-group docs zensical build --clean --strict -f zensical-next.toml
