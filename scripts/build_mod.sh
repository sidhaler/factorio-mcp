#!/usr/bin/env bash
# Build dist/<name>_<version>.zip from mod/mcp-advisor (deterministic: sorted entries, fixed mtimes).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

python3 - "$REPO_ROOT" <<'PY'
import json
import sys
import zipfile
from pathlib import Path

root = Path(sys.argv[1])
src = root / "mod" / "mcp-advisor"
info = json.loads((src / "info.json").read_text(encoding="utf-8"))
folder = f"{info['name']}_{info['version']}"
out = root / "dist" / f"{folder}.zip"
out.parent.mkdir(exist_ok=True)

files = sorted(
    p
    for p in src.rglob("*")
    if p.is_file() and not any(part.startswith(".") for part in p.relative_to(src).parts)
)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
    for path in files:
        arc = f"{folder}/{path.relative_to(src).as_posix()}"
        zi = zipfile.ZipInfo(arc, date_time=(2020, 1, 1, 0, 0, 0))
        zi.compress_type = zipfile.ZIP_DEFLATED
        zi.external_attr = 0o644 << 16
        zf.writestr(zi, path.read_bytes())
print(out)
PY
