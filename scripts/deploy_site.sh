#!/usr/bin/env bash
# Deploy just the site (page + Netlify Functions) without running the
# recommendation pipeline.
#
# - public/ (feed.xml, items.json, media) comes from the `feed` branch
# - index.html is re-rendered from that items.json with the current template
# - the JS + functions come from the working tree (main)
#
# Use it while iterating on the Mastodon / site part; the daily workflow keeps
# doing the real ranking.
set -euo pipefail

SITE="${NETLIFY_SITE_ID:-96b2fe37-a40c-4ffa-9d0d-94badc839f2b}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MSG="${1:-site deploy}"

TMP="$(mktemp -d)"
cleanup() {
  git -C "$ROOT" worktree remove --force "$TMP/feed" >/dev/null 2>&1 || true
  rm -rf "$TMP"
}
trap cleanup EXIT

echo "==> fetching the last published feed"
git -C "$ROOT" fetch -q origin feed
git -C "$ROOT" worktree add -q --detach "$TMP/feed" FETCH_HEAD

echo "==> re-rendering index.html from the existing items.json (no ranking)"
cp "$ROOT"/public/app.js "$ROOT"/public/local-refresh.js "$ROOT"/public/_headers "$TMP/feed/public/"
# -P keeps the worktree copy of mastodon_daily out of sys.path: we want the
# working tree code, but the worktree's config/items/output directory.
(cd "$TMP/feed" && PYTHONPATH="$ROOT" python -P -m mastodon_daily.main --render-only)

echo "==> deploying to Netlify"
netlify deploy --prod --site "$SITE" \
  --dir "$TMP/feed/public" \
  --functions "$ROOT/netlify/functions" \
  --message "$MSG"
