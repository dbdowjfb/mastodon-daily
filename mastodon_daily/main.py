"""Entry point: fetch signals + candidates, rank with local embeddings, emit RSS."""
import argparse
import json
import os
import random
import re
import sys
from datetime import datetime, timedelta, timezone

import yaml

from . import feed, ranker
from .masto import Mastodon, mirror_media, normalize

CONFIG_PATH = os.environ.get("CONFIG_PATH", "config.yaml")
ITEMS_PATH = os.environ.get("ITEMS_PATH", "public/items.json")

_KANA_HANGUL = re.compile(r"[\u3040-\u30ff\uac00-\ud7af]")
_HAN = re.compile(r"[\u4e00-\u9fff]")


def needs_translation(c: dict) -> bool:
    """True only when the post is demonstrably not Chinese."""
    lang = (c.get("language") or "").lower()
    if lang:
        return not lang.startswith("zh")
    t = c.get("text") or ""
    if _KANA_HANGUL.search(t):
        return True
    return not _HAN.search(t)


def load_config(path: str) -> dict:
    def _resolve(spec):
        name, _, default = spec.partition(",")
        val = os.environ.get(name)
        return default if val is None or val == "" else val

    def sub(v):
        if isinstance(v, str):
            return re.sub(r"\$\{([^}]+)\}", lambda m: _resolve(m.group(1)), v)
        if isinstance(v, dict):
            return {k: sub(x) for k, x in v.items()}
        if isinstance(v, list):
            return [sub(x) for x in v]
        return v

    with open(path, encoding="utf-8") as f:
        return sub(yaml.safe_load(f))


def log(*a):
    print("[masto-daily]", *a, flush=True)


def collect_signals(m, cfg):
    s = cfg["signals"]
    log("fetching interest signals (favourites/bookmarks/boosts)...")
    favs = m.favourites(s["favourites_limit"])
    bms = m.bookmarks(s["bookmarks_limit"])
    acct_id = cfg["mastodon"].get("account_id") or m.verify_credentials()["id"]
    boosts = m.boosts(acct_id, s["boosts_limit"])
    items, seen = [], set()
    for src, lst in (("fav", favs), ("bookmark", bms), ("boost", boosts)):
        for st in lst:
            n = normalize(st, src)
            if n["id"] in seen:
                continue
            seen.add(n["id"])
            items.append(n)
    items.sort(key=lambda x: x["created_at"] or "", reverse=True)
    log(f"  {len(favs)} fav / {len(bms)} bookmark / {len(boosts)} boost -> {len(items)} unique")
    return items, seen


def collect_candidates(m, cfg, engaged, seen_recommended=None):
    c = cfg["candidates"]
    cutoff = datetime.now(timezone.utc) - timedelta(hours=c["window_hours"])
    seen_recommended = seen_recommended or set()
    quota = c.get("source_quota") or {}
    log("fetching candidate timelines (home/local/global)...")
    sources = [
        ("home", m.home(c["home_limit"])),
        ("local", m.public(local=True, limit=c["local_limit"])),
        ("global", m.public(local=False, limit=c["global_limit"])),
    ]
    out, seen = [], set()
    for src, lst in sources:
        cap = int(quota.get(src, c.get("max_candidates", 60)) or 0)
        kept = 0
        for st in lst:
            if kept >= cap:
                break
            n = normalize(st, src)
            if not n["id"] or n["id"] in seen or n["id"] in engaged or n["id"] in seen_recommended:
                continue
            try:
                if datetime.fromisoformat(n["created_at"].replace("Z", "+00:00")) < cutoff:
                    continue
            except Exception:
                pass
            if not n["text"] and not n["media"]:
                continue
            seen.add(n["id"])
            out.append(n)
            kept += 1
        log(f"  {src}: {len(lst)} raw -> {kept} kept (quota {cap})")

    seed = c.get("random_seed")
    if seed not in (None, ""):
        random.Random(int(seed)).shuffle(out)
    else:
        random.shuffle(out)
    pool = out
    out = pool[: c["max_candidates"]]
    log(f"  total candidates: {len(out)} (pool {len(pool)})")
    return out, pool


def _strip(it: dict) -> dict:
    """Drop run-local fields (cached image paths) before serialising."""
    return {k: v for k, v in it.items() if not k.startswith("_")}


def write_snapshot(path: str, cfg: dict, signals, pool) -> None:
    """Persist a run's inputs so `mastodon_daily.eval` can replay them offline."""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    snap = {
        "created": datetime.now(timezone.utc).isoformat(),
        "signals": [_strip(s) for s in signals],
        "pool": [_strip(c) for c in pool],
        "settings": {
            "profile": cfg.get("profile") or {},
            "candidates": cfg.get("candidates") or {},
            "reranker": cfg.get("reranker") or {},
            "rank": cfg.get("rank") or {},
        },
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    log(f"wrote snapshot: {path} ({len(snap['signals'])} signals, {len(snap['pool'])} pool)")


def write_debug(scores: dict, candidates, picked: set, out_dir: str = "eval/debug") -> str:
    """Log every candidate's score components, so a pick can be explained."""
    if not scores or scores.get("combined") is None:
        return ""
    import numpy as np

    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"rank-{datetime.now(timezone.utc):%Y%m%d}.jsonl")

    def num(a, i):
        v = float(a[i])
        return None if np.isnan(v) else round(v, 4)

    with open(path, "w", encoding="utf-8") as f:
        for i, c in enumerate(candidates):
            f.write(json.dumps({
                "guid": c.get("id"),
                "source": c.get("source"),
                "author": c.get("author_acct"),
                "lang": c.get("language"),
                "picked": i in picked,
                "text": num(scores["text_z"], i),
                "image": num(scores["image_z"], i),
                "combined": num(scores["combined"], i),
                "text_raw": num(scores["text"], i),
                "image_raw": num(scores["image"], i),
            }, ensure_ascii=False) + "\n")
    log(f"wrote debug scores: {path}")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mastodon_daily.main", description="Build the daily Mastodon recommendation feed.")
    ap.add_argument("--dry-run", action="store_true", help="rank and print, but do not write feed/items.json")
    ap.add_argument("--dump", metavar="PATH", help="write an eval snapshot (signals + full candidate pool) to PATH")
    ap.add_argument(
        "--render-only",
        action="store_true",
        help="rewrite index.html/feed.xml from the existing items.json; no fetch, no models",
    )
    args = ap.parse_args(argv)

    cfg = load_config(CONFIG_PATH)

    if args.render_only:
        items = feed.load_items(ITEMS_PATH)
        if not items:
            log(f"no items at {ITEMS_PATH}; nothing to render")
            return 1
        feed.write_outputs(cfg, items)
        log(f"rendered {len(items)} items from {ITEMS_PATH} (no ranking)")
        return 0
    m = Mastodon(cfg["mastodon"]["base_url"], cfg["mastodon"]["access_token"])

    old_items = feed.load_items(ITEMS_PATH)
    seen_recommended = {it.get("guid") for it in old_items if it.get("guid")}

    signals, engaged = collect_signals(m, cfg)
    profile = signals[: cfg["profile"]["max_items"]]
    log(f"profile items: {len(profile)}")

    candidates, pool = collect_candidates(m, cfg, engaged, seen_recommended)
    if not candidates:
        log("no candidates; nothing to do")
        return 0

    top_n = min(cfg["rank"]["top_n"], len(candidates))

    tr_targets = [c for c in candidates if c.get("text") and needs_translation(c)]
    if tr_targets:
        log(f"pre-translating {len(tr_targets)} non-Chinese candidates for ranking...")
        try:
            for c, zh in zip(
                tr_targets,
                ranker.translate(cfg, [c["text"] for c in tr_targets], [c.get("language") for c in tr_targets]),
            ):
                if zh and zh != c["text"]:
                    c["text_zh"] = zh
        except Exception as e:
            log(f"  pre-translation failed, ranking on original text: {e}")

    # after translation so the snapshot matches what production actually ranks
    if args.dump:
        try:
            write_snapshot(args.dump, cfg, signals, pool)
        except Exception as e:
            log(f"snapshot failed: {e}")

    img_cfg = (cfg.get("reranker") or {}).get("image") or {}
    image_cache = {}
    if img_cfg.get("enabled"):
        log("preparing images for the image modality (CLIP)...")
        try:
            image_cache = ranker.prepare_images(profile, candidates, img_cfg)
            n_p = sum(1 for p in profile if p.get("_image_paths"))
            n_c = sum(1 for c in candidates if c.get("_image_paths"))
            log(f"  images: {len(image_cache)} downloaded, profile {n_p}/{len(profile)}, candidates {n_c}/{len(candidates)}")
        except Exception as e:
            image_cache = {}
            log(f"  image prep failed, ranking on text only: {e}")

    log(f"ranking {len(candidates)} candidates, asking for top {top_n}...")
    debug = {}
    try:
        picks = ranker.rank(cfg["llm"], profile, candidates, top_n, cfg.get("reranker"), debug=debug)
    except Exception as e:
        log(f"embedding ranking failed: {e}")
        picks = [{"index": i, "score": None, "reason": ""} for i in range(top_n)]

    ordered = []
    used = set()
    for p in picks:
        idx = p.get("index")
        if not isinstance(idx, int) or idx < 0 or idx >= len(candidates) or idx in used:
            continue
        used.add(idx)
        ordered.append((candidates[idx], p.get("reason", ""), p.get("score")))
    log(f"selected {len(ordered)} items")

    if debug:
        try:
            write_debug(debug, candidates, used)
        except Exception as e:
            log(f"debug scores failed: {e}")

    for c, reason, score in ordered[:5]:
        log(f"  [{score}] @{c['author_acct']}: {(c['text'] or '(图)')[:40]} — {reason}")

    if args.dry_run:
        log("dry run: not writing feed/items.json")
        return 0

    media_dir = os.path.join(cfg["feed"]["output_dir"], "media")
    base = cfg["feed"]["link"]
    for c, _, _ in ordered:
        if c.get("media"):
            c["media"] = mirror_media(c["media"][:4], media_dir, base, cached=image_cache)
        if c.get("text_zh"):
            c["translation"] = c["text_zh"]

    targets = [(c, c["text"]) for c, _, _ in ordered if c.get("text") and needs_translation(c) and not c.get("translation")]
    if targets:
        log(f"translating {len(targets)} more posts for display...")
        for c, tr in zip(
            (t[0] for t in targets),
            ranker.translate(cfg, [t[1] for t in targets], [t[0].get("language") for t in targets]),
        ):
            c["translation"] = tr

    new_items = [feed.make_item(c, reason, score, cfg["feed"]["link"]) for c, reason, score in ordered]
    merged = feed.merge_items(old_items, new_items, cfg["feed"]["max_items_kept"])
    feed.write_outputs(cfg, merged)
    with open(ITEMS_PATH, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    log(f"wrote {len(new_items)} new items; feed now has {len(merged)} total")
    return 0


if __name__ == "__main__":
    sys.exit(main())
