#!/bin/zsh
# Build the fresh-history public mirror. NEVER flip the private repo public:
# its history carries personal data. This script copies the shippable tree,
# scans it for personal strings and secrets, and creates a brand-new git
# repo with a single initial commit. It REFUSES to finish on any hit.
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${1:?usage: mirror.sh /path/to/new/mirror-dir}"
[ -e "$DEST" ] && { echo "refusing: $DEST exists"; exit 1; }

mkdir -p "$DEST"
rsync -a "$SRC/" "$DEST/" \
  --exclude .git --exclude candidate/ --exclude seeds/import/ \
  --exclude docs/ --exclude .claude/ --exclude __pycache__ \
  --exclude .pytest_cache --exclude "*.xlsx"

cd "$DEST"
echo "== personal-string scan =="
# Personal identifiers only. Generic immigration vocabulary (F-1, ISSS,
# OPT) legitimately appears in the privacy deny-list and design notes.
PATTERNS='Ammar|[Aa]ziz|Buraak|Penn|Wharton|ammarabdullah|CIP 40\.0801'
if grep -rInE "$PATTERNS" . --exclude-dir=.git \
     --exclude=test_templating.py --exclude=mirror.sh; then
  echo "REFUSED: personal strings above must not ship"; exit 1
fi
echo "clean"
echo "== secrets scan =="
if command -v gitleaks >/dev/null; then
  gitleaks detect --source . --no-git
else
  grep -rInE 'sk-ant-|oat01|AKIA[A-Z0-9]{16}|xox[bp]-' . \
    --exclude-dir=.git --exclude=mirror.sh \
    && { echo "REFUSED: secret-shaped strings"; exit 1; } || echo "clean (install gitleaks for the full scan)"
fi
echo "== tests on the mirror tree =="
python3 -m pytest -q || { echo "REFUSED: tests fail in the mirror"; exit 1; }

git init -q && git add -A
git commit -q -m "scout v0.1 — personal job-scouting engine with the Candidate Pack"
git tag v0.1
echo "mirror ready at $DEST (branch $(git rev-parse --abbrev-ref HEAD), tag v0.1)"
echo "next: create an EMPTY public repo on GitHub and push this."
