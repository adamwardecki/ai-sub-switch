#!/usr/bin/env bash
# Build a development app, quit the running one and open the fresh build.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Keep builds outside the worktree: archiving a workspace deletes it, and a
# running app whose bundle is gone cannot restart its recovery helper.
OUTPUT="${AISUB_DEV_OUTPUT:-$HOME/Applications/AI Subscription Switcher Dev}"
BUNDLE_ID="com.ai-sub-switch.app"
KEEP=2

cd "$ROOT"
STAMP="$(date +%s)"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)"
APP="$OUTPUT/AI Subscription Switcher $STAMP.app"

# Recovery only starts from an Apple-signed app, so prefer a local Apple
# Development certificate (override with AISUB_IDENTITY) over ad-hoc signing.
IDENTITY="${AISUB_IDENTITY:-$(security find-identity -v -p codesigning \
  | sed -n 's/.*"\(Apple Development: [^"]*\)".*/\1/p' | head -1)}"
if [ -n "$IDENTITY" ]; then
  SIGN=(--identity "$IDENTITY")
else
  echo "No Apple Development certificate found; ad-hoc build cannot start recovery." >&2
  SIGN=(--development)
fi

uv run --locked --group build python scripts/build-app.py \
  --arch "$(uname -m)" --version "$VERSION" --build "$STAMP" \
  "${SIGN[@]}" --output "$APP"

osascript -e "tell application id \"$BUNDLE_ID\" to quit" >/dev/null 2>&1 || true
for _ in $(seq 50); do
  pgrep -x SwitcherApp >/dev/null || break
  sleep 0.1
done
if pgrep -x SwitcherApp >/dev/null; then
  pkill -x SwitcherApp || true
  sleep 0.5
fi

open "$APP"

# Keep only the newest builds.
ls -d "$OUTPUT"/*.app 2>/dev/null | sort -r | tail -n +"$((KEEP + 1))" | while IFS= read -r old; do
  rm -rf "$old"
done

echo "Opened $APP"
