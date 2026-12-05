"""Offline evaluation for the reranker: no network, no publishing, no waiting.

Three complementary metrics, all computed with the production scorer
(`ranker.score_vectors`), so a number here always describes the code that ships:

  A. separability   given my history, are my own liked posts ranked above
                    today's timeline noise?          -> AUC / recall@k / MRR
  B. leave-one-out  if one of my liked posts had appeared in today's pool,
                    would the ranker pick it?        -> hit@k / MRR
  C. stability      how much of the top-k survives a different candidate
                    sample?                          -> overlap@k
                    A low value means sampling, not the model, decides the
                    feed; fix that before tuning anything else.

Vectors are computed once per snapshot and cached in memory, so a grid of
configs is just numpy.

Usage:
  python -m mastodon_daily.main --dry-run --dump eval/snapshots/2026-12-06.json
  python -m mastodon_daily.eval --snapshot eval/snapshots/2026-12-06.json
  python -m mastodon_daily.eval --snapshot ... --grid explore=0,0.2,0.5
  python -m mastodon_daily.eval --snapshot ... --grid image.weight=0,0.3,0.5
"""
import argparse
import copy
import itertools
import json
import os
import random

from . import ranker
from .masto import cache_media


def _log(*a):
    print("[eval]", *a, flush=True)


def load_snapshot(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _key(it: dict):
    return str(it.get("id") or it.get("guid") or id(it))


def _set(cfg: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    d = cfg
    for p in parts[:-1]:
        d = d.setdefault(p, {})
        if not isinstance(d, dict):
            raise ValueError(f"cannot set {dotted}: {p} is not a mapping")
    d[parts[-1]] = value


# grid keys are relative to `reranker` unless they name a top-level config section
_SECTIONS = {"reranker", "rank", "candidates", "profile", "feed", "signals", "llm", "mastodon"}


def _grid_key(key: str) -> str:
    """`explore=0.2` means `reranker.explore`; `candidates.max_candidates=90` stays as-is."""
    return key if key.split(".")[0] in _SECTIONS else f"reranker.{key}"


def _coerce(v: str):
    for cast in (int, float):
        try:
            return cast(v)
        except ValueError:
            pass
    return v


# ---------------------------------------------------------------- vectors

def build_vectors(reranker_cfg: dict, items, np) -> tuple:
    """{item_key: text_vec}, {item_key: image_vec}. Missing modalities are simply absent."""
    from sentence_transformers import SentenceTransformer

    text_vecs, image_vecs = {}, {}

    texts = []
    for it in items:
        t = ranker._candidate_text(it)
        if t:
            texts.append((_key(it), t))
    if texts:
        try:
            model = SentenceTransformer(
                reranker_cfg["model"],
                trust_remote_code=bool(reranker_cfg.get("trust_remote_code", True)),
            )
            vecs = ranker._encode(model, [t for _, t in texts], reranker_cfg)
            for (k, _), v in zip(texts, vecs):
                text_vecs[k] = np.asarray(v, dtype=np.float32)
        except Exception as e:
            _log(f"text vectors unavailable: {e}")

    img_cfg = reranker_cfg.get("image") or {}
    if img_cfg.get("enabled"):
        per = max(1, ranker._int_opt(img_cfg, "max_images_per_post", 1))
        urls = list(dict.fromkeys(
            u for it in items for u in (it.get("media") or [])[:per] if u
        ))
        if urls:
            try:
                paths = cache_media(urls, timeout=ranker._int_opt(img_cfg, "timeout", 20))
                uniq = list(dict.fromkeys(paths.values()))
                model = SentenceTransformer(img_cfg["model"])
                vecs, kept = ranker._encode_images(model, uniq, np)
                if vecs is not None:
                    path_vec = {uniq[j]: vecs[r] for r, j in enumerate(kept)}
                    # one image may be shared by several posts: map it to every owner
                    for it in items:
                        for u in (it.get("media") or [])[:per]:
                            v = path_vec.get(paths.get(u))
                            if v is not None:
                                image_vecs[_key(it)] = np.asarray(v, dtype=np.float32)
                                break
            except Exception as e:
                _log(f"image vectors unavailable: {e}")

    return text_vecs, image_vecs


def _matrix(vecs: dict, keys, np):
    dims = [v.shape[0] for k in keys if (v := vecs.get(k)) is not None]
    if not dims:
        return None
    out = np.full((len(keys), dims[0]), np.nan, dtype=np.float32)
    for i, k in enumerate(keys):
        v = vecs.get(k)
        if v is not None:
            out[i] = v
    return out


# ---------------------------------------------------------------- metrics

def auc(pos, neg, np) -> float:
    p = pos[~np.isnan(pos)]
    n = neg[~np.isnan(neg)]
    if not len(p) or not len(n):
        return float("nan")
    gt = float((p[:, None] > n[None, :]).sum())
    eq = float((p[:, None] == n[None, :]).sum())
    return (gt + 0.5 * eq) / (len(p) * len(n))


def rank_metrics(pos, neg, k: int, np) -> tuple:
    """recall@k and MRR of the positives when ranked against the negatives."""
    p = pos[~np.isnan(pos)]
    n = neg[~np.isnan(neg)]
    if not len(p):
        return float("nan"), float("nan")
    allv = np.concatenate([p, n])
    order = np.argsort(-allv, kind="stable")
    ranks = np.empty(len(allv), dtype=int)
    ranks[order] = np.arange(1, len(allv) + 1)
    pranks = ranks[: len(p)]
    recall = float((pranks <= k).sum()) / float(min(k, len(p)))
    mrr = float(np.mean(1.0 / pranks))
    return recall, mrr


def top_k_indices(scores, k: int, np):
    order = np.argsort(np.where(np.isnan(scores), -np.inf, scores))[::-1]
    return [int(i) for i in order[:k] if not np.isnan(scores[i])]


def top_k_ids(items, scores, k: int, np):
    """Post ids of the top-k scores (not positions: candidate order varies)."""
    return [_key(items[i]) for i in top_k_indices(scores, k, np)]


def overlap_at_k(a, b, k: int) -> float:
    if not a or not b:
        return float("nan")
    return len(set(a[:k]) & set(b[:k])) / float(k)

# ---------------------------------------------------------------- evaluate

def _score(reranker_cfg, prof_items, cand_items, text_vecs, image_vecs, np):
    prof_t = _matrix(text_vecs, [_key(i) for i in prof_items], np)
    prof_i = _matrix(image_vecs, [_key(i) for i in prof_items], np)
    cand_t = _matrix(text_vecs, [_key(i) for i in cand_items], np)
    cand_i = _matrix(image_vecs, [_key(i) for i in cand_items], np)
    return ranker.score_vectors(prof_t, cand_t, prof_i, cand_i, reranker_cfg, np)


def evaluate(cfg: dict, snap: dict, np, text_vecs: dict, image_vecs: dict, seeds=(0, 1, 2)) -> dict:
    rer = dict(cfg.get("reranker") or {})
    signals = snap.get("signals") or []
    pool = snap.get("pool") or []
    top_n = int((cfg.get("rank") or {}).get("top_n", 20))
    max_cand = int((cfg.get("candidates") or {}).get("max_candidates", 60))
    prof_max = int((cfg.get("profile") or {}).get("max_items", 30))

    if not text_vecs and not image_vecs:
        raise SystemExit("no vectors: install `.[embed]` and check reranker.image.model")

    def sample(seed):
        arr = list(pool)
        random.Random(seed).shuffle(arr)
        return arr[:max_cand]

    # ---- A: separability (positives = newest signals, profile = the rest)
    n_pos = min(top_n, max(1, len(signals) // 3))
    pos_items = signals[:n_pos]
    prof_items = signals[n_pos:][:prof_max]
    cands = sample(seeds[0])
    comp = _score(rer, prof_items, pos_items + cands, text_vecs, image_vecs, np)
    pos_scores = comp["combined"][:n_pos]
    cand_scores = comp["combined"][n_pos:]
    sep_auc = auc(pos_scores, cand_scores, np)
    sep_recall, sep_mrr = rank_metrics(pos_scores, cand_scores, top_n, np)

    # ---- B: leave-one-out over the positives
    hits, mrrs = 0, []
    for i, item in enumerate(pos_items):
        prof = [s for j, s in enumerate(signals) if j != i][:prof_max]
        cand_list = cands + [item]
        comp = _score(rer, prof, cand_list, text_vecs, image_vecs, np)
        order = np.argsort(np.where(np.isnan(comp["combined"]), -np.inf, comp["combined"]))[::-1]
        rank = int(list(order).index(len(cand_list) - 1)) + 1
        mrrs.append(1.0 / rank)
        hits += 1 if rank <= top_n else 0
    loo_hit = hits / float(len(pos_items)) if pos_items else float("nan")
    loo_mrr = float(np.mean(mrrs)) if mrrs else float("nan")
    # ---- C: stability across candidate samples
    tops = []
    for s in seeds:
        c = sample(s)
        comp = _score(rer, signals[:prof_max], c, text_vecs, image_vecs, np)
        tops.append(top_k_ids(c, comp["combined"], top_n, np))
    pairs = [overlap_at_k(a, b, top_n) for a, b in itertools.combinations(tops, 2)]

    # ---- coverage + the top-k list itself (for the HTML report)
    comp = _score(rer, signals[:prof_max], cands, text_vecs, image_vecs, np)
    hits_t, hits_i = comp["has_text"], comp["has_image"]
    top = top_k_indices(comp["combined"], top_n, np)
    picked = [
        {
            "author": cands[i].get("author_acct"),
            "source": cands[i].get("source"),
            "text": (cands[i].get("text") or cands[i].get("text_zh") or "(图)")[:120],
            "text_z": _f(comp["text_z"], i, np),
            "image_z": _f(comp["image_z"], i, np),
            "combined": _f(comp["combined"], i, np),
        }
        for i in top
    ]

    return {
        "text_coverage": int(hits_t.sum()),
        "image_coverage": int(hits_i.sum()),
        "n_candidates": len(cands),
        "n_pool": len(pool),
        "n_positives": len(pos_items),
        "sep_auc": _r(sep_auc),
        "sep_recall": _r(sep_recall),
        "sep_mrr": _r(sep_mrr),
        "loo_hit": _r(loo_hit),
        "loo_mrr": _r(loo_mrr),
        "overlap": _r(float(np.nanmean(pairs)) if pairs else float("nan")),
        "picked": picked,
    }


def _f(arr, i, np):
    if arr is None:
        return None
    v = float(arr[i])
    return None if np.isnan(v) else round(v, 3)


def _r(v):
    return None if v is None or v != v else round(float(v), 3)


# ---------------------------------------------------------------- output

COLS = ("sep_auc", "sep_recall", "sep_mrr", "loo_hit", "loo_mrr", "overlap")


def print_table(rows) -> None:
    head = f"{'label':<28}" + "".join(f"{c:>11}" for c in COLS) + f"{'img':>7}"
    print(head)
    print("-" * len(head))
    for r in rows:
        cells = "".join(f"{(r['metrics'].get(c) if r['metrics'].get(c) is not None else float('nan')):>11.3f}" for c in COLS)
        print(f"{r['label']:<28}{cells}{r['metrics']['image_coverage']:>7}")


def write_report(path: str, rows) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    parts = [
        "<!doctype html><meta charset='utf-8'><title>reranker eval</title>",
        "<style>body{font:14px/1.5 system-ui;margin:2rem;max-width:1100px}"
        "table{border-collapse:collapse;width:100%;margin:1rem 0}"
        "td,th{border-bottom:1px solid #ddd;padding:4px 8px;text-align:left;vertical-align:top}"
        "code{background:#f4f4f4;padding:1px 4px;border-radius:3px}"
        ".row{display:flex;gap:2rem;flex-wrap:wrap}.col{flex:1;min-width:480px}</style>",
    ]
    for r in rows:
        m = r["metrics"]
        parts.append(
            f"<h2>{r['label']}</h2><p>"
            f"AUC <code>{m['sep_auc']}</code> · recall@{m['n_positives']} <code>{m['sep_recall']}</code> · "
            f"MRR <code>{m['sep_mrr']}</code> · LOO hit <code>{m['loo_hit']}</code> · "
            f"LOO MRR <code>{m['loo_mrr']}</code> · overlap <code>{m['overlap']}</code> · "
            f"text {m['text_coverage']}/{m['n_candidates']} · image {m['image_coverage']}/{m['n_candidates']}"
            f" · pool {m['n_pool']}"
            + (" (pool &le; max_candidates: overlap is trivially 1.0)" if m["n_pool"] <= m["n_candidates"] else "")
            + "</p>"
        )
        parts.append("<table><tr><th>#</th><th>author</th><th>src</th><th>text</th><th>text_z</th><th>img_z</th><th>combined</th></tr>")
        for i, p in enumerate(m["picked"], 1):
            parts.append(
                f"<tr><td>{i}</td><td>{p['author']}</td><td>{p['source']}</td>"
                f"<td>{_esc(p['text'])}</td><td>{p['text_z']}</td><td>{p['image_z']}</td><td>{p['combined']}</td></tr>"
            )
        parts.append("</table>")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(parts))
    _log(f"report: {path}")


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def variant_label(base_cfg: dict, override: dict) -> str:
    if not override:
        return "baseline"
    return " ".join(f"{k}={v}" for k, v in override.items())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="mastodon_daily.eval", description="Offline reranker evaluation from a snapshot.")
    ap.add_argument("--snapshot", required=True, help="snapshot written by `main --dump`")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--grid", action="append", default=[], metavar="KEY=V1,V2",
                    help="sweep a dotted config key, e.g. explore=0,0.2 or image.weight=0,0.3")
    ap.add_argument("--seeds", default="0,1,2", help="candidate-sampling seeds for the stability metric")
    ap.add_argument("--results", default="eval/results.jsonl")
    ap.add_argument("--report", default="eval/report.html")
    args = ap.parse_args(argv)

    import numpy as np

    from .main import load_config

    cfg = load_config(args.config)
    snap = load_snapshot(args.snapshot)

    axes = []
    for spec in args.grid:
        key, _, vals = spec.partition("=")
        axes.append((key.strip(), [_coerce(v.strip()) for v in vals.split(",") if v.strip()]))

    combos = list(itertools.product(*[v for _, v in axes])) if axes else [()]
    seeds = tuple(int(s) for s in args.seeds.split(",") if s.strip())

    _log(f"embedding {args.snapshot} once ...")
    text_vecs, image_vecs = build_vectors(cfg.get("reranker") or {}, (snap.get("signals") or []) + (snap.get("pool") or []), np)
    _log(f"vectors: text {len(text_vecs)}, image {len(image_vecs)}")

    rows = []
    for combo in combos:
        override = dict(zip([k for k, _ in axes], combo))
        vcfg = copy.deepcopy(cfg)
        for k, v in override.items():
            _set(vcfg, _grid_key(k), v)
        label = variant_label(cfg, override)
        _log(f"evaluating {label} ...")
        metrics = evaluate(vcfg, snap, np, text_vecs, image_vecs, seeds=seeds)
        rows.append({"label": label, "override": override, "metrics": metrics, "snapshot": args.snapshot})

    print_table(rows)

    os.makedirs(os.path.dirname(os.path.abspath(args.results)) or ".", exist_ok=True)
    with open(args.results, "a", encoding="utf-8") as f:
        for r in rows:
            m = dict(r["metrics"])
            m.pop("picked", None)
            f.write(json.dumps({"label": r["label"], "override": r["override"],
                                "snapshot": r["snapshot"], **m}, ensure_ascii=False) + "\n")
    _log(f"appended {len(rows)} row(s) to {args.results}")

    write_report(args.report, rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
