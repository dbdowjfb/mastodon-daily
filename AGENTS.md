# AGENTS.md

This repo builds a daily Mastodon recommendation RSS feed: fetch favourites/bookmarks/boosts as interest signals, pull candidates from home + public(local) + public(global), rank with local embeddings (text via jina, images via CLIP), emit `public/feed.xml` and `public/index.html`, then publish via a Netlify **Deploy Preview** (the GitHub Action pushes `public/` to a `feed` branch). The daily trigger is the `hw` VPS (GitHub cron is unreliable).

## Key files
- `mastodon_daily/main.py` — entrypoint (`python -m mastodon_daily.main`). Loads `config.yaml` with `${ENV,default}` substitution.
- `mastodon_daily/masto.py` — minimal Mastodon API client. Normalizes statuses (unwraps reblogs), strips HTML, collects media preview URLs + the author's own alt text (`media_alt`), paginates via `Link` header. `cache_media()` downloads images for embedding (`{url: local_path}`, per-URL failures skipped); `mirror_media()` self-hosts them and reuses that cache instead of re-downloading.
- `mastodon_daily/ranker.py` — ranking + translation. `rank()` tries the **local embedding reranker** (`_rank_embeddings`) and falls back to the keyword+media heuristic (`_rank_heuristic`). Two modalities, **same scorer** (`_maxsim_scores` = Top-`top_k` MaxSim over profile documents + `explore`×LinUCB bonus), each z-scored then combined with `reranker.text_weight` / `reranker.image.weight`: text via `jinaai/jina-embeddings-v5-text-nano`, images via `sentence-transformers/clip-ViT-B-32` (`_encode_images` skips unreadable files one by one). Embeddings run locally via `sentence-transformers` (no API); returns `None` on any failure → heuristic. Images are **not** converted to text any more (the old `caption`/BLIP path is gone) — `prepare_images()` downloads each post's first `max_images_per_post` image into `_image_paths`. Also translation: `needs_translation` (main.py) picks the non-Chinese posts, and `translate_to_zh` batches them to DeepSeek (chunks of 16), retries 429/5xx with backoff, and **splits a failing chunk in half** (≤4 levels) before giving up; it logs `translate: n/total succeeded`. DeepSeek JSON chat ranking was abandoned (returns empty `content`, text in `reasoning_content`) — keep any LLM JSON parsing tolerant (first `{ ... }`).
- `mastodon_daily/feed.py` — merges `public/items.json` (history), dedupes by `guid`, sorts by pubDate desc, writes RSS + index. Image `alt=` and the `🖼` caption line come from `media_alt` (the post's own descriptions).
- `config.yaml` — all tunables (limits, window_hours, max_candidates, rank.top_n, `reranker` block, LLM params). Defaults: DeepSeek `deepseek-flash` (`llm.*`), reranker `jinaai/jina-embeddings-v5-text-nano` with `encode_kwargs: {task: retrieval, prompt_name: document}`, `top_k: 3`, `explore: 0.5`, `text_weight: 0.7`; `reranker.image` = CLIP ViT-B/32, `enabled: true`, `weight: 0.3`, `max_images_per_post: 1`, `max_profile_images: 30`, `max_images: 60`, `timeout: 20`.
- `.github/workflows/daily.yml` — the build+publish path. `on: workflow_dispatch` only (no cron; GitHub's is unreliable — `hw` triggers it). Installs CPU-only torch + `.[embed,test]`, caches `~/.cache/huggingface` (key names both models — bump it when a model changes), runs pytest, builds **fresh** (`rm -f public/items.json …`), runs `python -m mastodon_daily.main`, then force-pushes `public/` to the **`feed` branch** → Netlify Deploy Preview. `FEED_LINK` is the Deploy Preview URL.
- `netlify.toml` — `publish = "public"`; `[context.deploy-preview]`/`[context.branch-deploy]` set the command to a no-op (the `feed` branch already carries built `public/`, so Netlify only serves it); sets `Content-Type: application/rss+xml` for `/feed.xml`.
- `scripts/netlify_build.sh` — alternative build (venv → CPU torch → pytest → fresh data → main) used by the earlier "build on Netlify" path; not used by the current GH-Action path. Kept for local/Netlify builds.
- `netlify/functions/daily-cron.mjs` — legacy Netlify scheduled function that POSTs `BUILD_HOOK_URL`. Not part of the current chain (it only triggers skipped production builds while the team is credit-paused); remove when redeploying to Netlify.
- `tests/` — offline pytest suite: translation (chunk/retry/parse-failure), ranking (fake embeddings + fake image encoder + heuristic fallback), image prep caps (`prepare_images`), feed item link/translation/`media_alt`, config `${VAR,default}` substitution (empty env → default).
- `public/` — generated artifacts (`feed.xml`, `index.html`, `items.json`, `media/`). Rebuilt fresh by the GH Action and force-pushed to the `feed` branch each run; the copies on `main` are just a snapshot.

## Commands
- Local run: `mkdir -p public && python -m mastodon_daily.main` (requires env vars below). Run from repo root with `PYTHONPATH` set if needed, or `pip install -e .`.
- Install in dev: `pip install -e .` (or `uv pip install -e .`); embeddings need `pip install -e ".[embed]"`.
- Tests: `python -m pytest -q` (install `pip install -e ".[test]"` first). Tests are offline — HTTP is monkeypatched and `sentence_transformers` is faked, so no model download.

## Environment variables (required for real run)
- `MASTODON_BASE_URL` (default `https://mas.to`)
- `MASTODON_TOKEN` (Mastodon access token)
- `MASTODON_ACCOUNT_ID` (optional; if empty uses `verify_credentials`)
- `DEEPSEEK_API_KEY`
- `DEEPSEEK_BASE_URL` (default `https://api.deepseek.com`)
- `DEEPSEEK_MODEL` (default `deepseek-flash`)
- `FEED_LINK` (e.g. Netlify site URL used in RSS channel; build script defaults it to Netlify's `$URL`)

## Execution flow
1. `collect_signals` pulls favourites (limit), bookmarks (limit), and this account's boosts (`/api/v1/accounts/:id/statuses?exclude_replies=true`) → dedupe by id → sort newest first → `profile = signals[:profile.max_items]`.
2. `collect_candidates` pulls home, public(local=true), public(local=false) with limits → normalize, skip engaged IDs, skip older than `window_hours`, skip empty (no text+no media), dedupe → cap `max_candidates`.
3. If `reranker.image.enabled`, `prepare_images` downloads each item's first `max_images_per_post` image into `_image_paths` (profile capped by `max_profile_images`, candidates by `max_images`, image-less posts served first; every failure is swallowed → that post stays text-only). `rank` then runs the local embedding reranker when `reranker.enabled` (top `rank.top_n`): text and image both scored with Top-k MaxSim + exploration, z-scored per modality and combined by weight; leftover slots are filled as `多样性补位`. Falls back to the keyword heuristic if `sentence-transformers` is missing or the models fail. Any LLM JSON parsing should tolerate `reasoning_content` with empty `content` (extract first `{ ... }`).
4. Build items, merge with `public/items.json` (dedupe by guid, keep newest first, trim to `feed.max_items_kept`), write `feed.xml` + `index.html` + `items.json`.

## Conventions / gotchas
- Normalization unwraps `reblog` to original post (recommend the original). Media uses `preview_url` if present, else `url`. HTML stripped.
- Candidate dedupe includes `engaged` set (signals) to avoid re-recommending what you already interacted with.
- `items.json` is the history file committed to repo (acts as dedupe + rolling window). Don’t delete it unless intentionally resetting.
- Ranker: embeddings are computed locally in CI (free); the jina v5 model requires `peft` and `task=retrieval` (do **not** pass those kwargs to CLIP — `_encode_images` uses plain `encode`). If a model/dep is unavailable `_rank_embeddings` returns `None` (or drops that modality) and the heuristic runs — the feed never fails for this reason. One unreadable image file only loses that image, not the whole modality.
- Image modality runs only on GitHub Actions: it needs CLIP + a text model + ~120 image downloads (≈1 extra minute on `ubuntu-latest`). `hw` (960 MB, no swap) can only trigger the workflow, never run it.
- DeepSeek chat completions: `response_format: {"type":"json_object"}` requires "json" in prompt; some models return reasoning separately, so parse the first `{ ... }` from `content` **or** `reasoning_content`. `translate_to_zh` retries 429/5xx, splits a failing batch in half, logs `translate: n/total succeeded`, and returns untranslatable text as-is. `needs_translation` (main.py) skips Chinese (language `zh*`, or Han without kana/hangul) — edge cases (kanji-only Japanese, mislabelled `und`/language) are known and untested.
- RSS channel uses `FEED_LINK` for `<link>`; feed items include media thumbnails in description (HTML). `netlify.toml` forces RSS content-type.
- Action commits with bot identity and deploys to Netlify using `NETLIFY_AUTH_TOKEN` + `NETLIFY_SITE_ID`. Workflow uses `fetch-depth: 0` (not strictly required but fine).
- Netlify team SSO can redirect unauthenticated requests; use the deploy permalink or published alias as `FEED_LINK` for RSS readers (the current setup points to the site alias after disabling SSO).
- Config uses `${VAR,default}` substitution in `load_config` (comma-separated default). Empty account_id falls back to verify_credentials.
- Keep changes minimal and repo-specific; avoid generic advice. Trust executable sources (config/workflows/code) over docs when conflicting.

## Scheduling & deployment (current, verified)
Chain: **hw VPS cron → GitHub Actions (compute) → push `public/` to `feed` branch → Netlify Deploy Preview**.
- **Timer**: on `hw` (see below), root crontab `0 18 * * *` — hw is US/Eastern, so 18:00 EDT = 22:00 UTC = 06:00 +08. Runs `/root/mastodon-daily-trigger.sh`, which POSTs the GitHub API `workflow_dispatch` for `daily.yml` (PAT at `/root/.config/mastodon-daily/gh_token`, scope includes `workflow`). GitHub's own cron is unreliable, hence hw. **DST caveat**: when US/Eastern switches to EST the same cron fires at 23:00 UTC = 07:00 +08; for exact year-round 06:00 +08, set hw's TZ to UTC (`timedatectl set-timezone UTC`) and use `0 22 * * *`.
- **Compute**: `.github/workflows/daily.yml` (ubuntu runner) — CPU torch + `.[embed,test]`, pytest, build fresh, force-push `public/` to `feed`.
- **Publish**: pushes to the `feed` branch trigger Netlify; the **live feed verified working is https://mstdndaily.netlify.app/feed.xml** (this is `FEED_LINK`, in `config.yaml` and hardcoded in the workflow). The old `deploy-preview-1--mastodon-daily-feed.netlify.app` URL is **frozen** (PR #1 no longer exists, so Netlify never rebuilds it) — don't point readers at it.
- Netlify site `mastodon-daily-feed` (id `d13e7258-52b0-43b2-b040-6b1f6ac3cf03`), Git-linked (GitHub App, prod branch `main`); site env vars: `MASTODON_*`, `DEEPSEEK_API_KEY`, `FEED_LINK`, `BUILD_HOOK_URL`.
- **Gotchas**: (a) there is no `feed` → `main` PR any more, so the `deploy-preview-1` URL is dead/stale; the working URL is the `mstdndaily` alias. (b) Production deploys on `main` are skipped (credits) — pushes to `main` are only for code. (c) Don't re-add a `/feed.xml → /feed.xml` `force = true` redirect (404s).

## History
- Images were first captioned to text (BLIP / vision API) and folded into the text embedding, then replaced by **CLIP image-image similarity** (2026-12): the caption path, its config block, and its tests were removed. Rationale: a real image vector scores image-only posts, which the caption path could only describe in words.
- GitHub cron (`schedule: cron '0 22 * * *'`) proved unreliable (3–5 h late, skipped slots) → replaced by the `hw` trigger.
- Netlify production deploys cost 15 credits each (Free = 300/mo) → the team got credit-paused → publishing moved to a free Deploy Preview (branch deploy / deploy previews are unlimited).
- `scripts/netlify_build.sh`, `netlify.toml`'s build command, and `netlify/functions/daily-cron.mjs` are leftovers from the earlier "build on Netlify" design.

## hw server (self-hosted VPS, reachable via `ssh hw`)
- Hostwinds VPS, Debian 12, kernel 6.1, x86_64. **1 vCPU** (Xeon E5-2670 v2), **960 MB RAM with no swap**, 30 GB disk (22 GB free), idle (load ~0).
- Tools: `python3.11` (no `pip`), `docker`, `git`; **passwordless sudo** available. Network OK to GitHub (200), mas.to (200), DeepSeek (401 = reachable), rss.arxiv.org (200), api.netlify.com (reachable). Also runs the `ntfy` service.
- Fitness:
  - **As a scheduler/trigger only** (curl GitHub API): plenty — negligible CPU/RAM. Recommended.
  - **As a full runner** (torch + jina-v5 + CLIP): RAM is the limit. 960 MB with no swap is tight for loading both embedding models; would need a swapfile (`sudo`) + running the two models in separate processes, and Netlify deploy would have to switch to the Netlify API/CLI (the GH Action does it today). Feasible but heavier/more fragile than triggering GitHub.
