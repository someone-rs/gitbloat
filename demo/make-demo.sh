#!/usr/bin/env bash
# Build a small demo repository with a classic .git-bloat story:
# a big video and dataset were committed, then "deleted" -- but they
# still live in history. Usage: ./make-demo.sh [dir]  (default: ./demo-repo)
set -euo pipefail
DIR="${1:-demo-repo}"
rm -rf "$DIR"
mkdir -p "$DIR/src" "$DIR/assets" "$DIR/data"
cd "$DIR"
git init -q -b main
git config user.email "demo@example.com"
git config user.name "Demo"

python3 - <<'PY'
import random, pathlib
def blob(path, size, seed):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(random.Random(seed).randbytes(size))
pathlib.Path("src/app.py").write_text("print('hello')\n" * 40)
blob("assets/logo.png", 180_000, 1)
blob("assets/intro.mp4", 4_800_000, 2)
blob("data/training-set.zip", 2_600_000, 3)
PY
git add -A && git commit -qm "initial import"

# "Oops, those shouldn't be in git" -- deleted from HEAD, not from .git.
git rm -q assets/intro.mp4 data/training-set.zip
python3 - <<'PY'
import random, pathlib
pathlib.Path("assets/hero.jpg").write_bytes(random.Random(4).randbytes(950_000))
PY
git add -A && git commit -qm "remove big files, add hero image"

echo "Demo repo ready in $DIR -- now run: gitbloat $DIR"
