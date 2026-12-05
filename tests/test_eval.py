import json

import pytest

from mastodon_daily import eval as ev


def test_auc_and_rank_metrics():
    np = pytest.importorskip("numpy")

    pos = np.array([0.9, 0.8, 0.7])
    neg = np.array([0.1, 0.2, 0.3])
    assert ev.auc(pos, neg, np) == 1.0

    recall, mrr = ev.rank_metrics(pos, neg, 2, np)
    assert recall == 1.0                      # both positives inside top-2
    assert mrr == pytest.approx((1 / 1 + 1 / 2 + 1 / 3) / 3)

    # all-NaN input must not blow up
    nan = np.array([np.nan])
    recall_nan, mrr_nan = ev.rank_metrics(nan, neg, 2, np)
    assert recall_nan != recall_nan and mrr_nan != mrr_nan   # NaN, not an exception


def test_overlap_at_k():
    assert ev.overlap_at_k([1, 2, 3], [3, 2, 9], 3) == pytest.approx(2 / 3)
    assert ev.overlap_at_k([], [1], 1) != ev.overlap_at_k([], [1], 1)  # NaN


def test_set_nested_key():
    cfg = {"a": {"b": {"c": 1}}}
    ev._set(cfg, "a.b.c", 2)
    ev._set(cfg, "a.d", 3)
    assert cfg == {"a": {"b": {"c": 2}, "d": 3}}


def test_grid_keys_are_reranker_relative_by_default():
    assert ev._grid_key("explore") == "reranker.explore"
    assert ev._grid_key("image.weight") == "reranker.image.weight"
    assert ev._grid_key("candidates.max_candidates") == "candidates.max_candidates"

    cfg = {"reranker": {"explore": 0.5, "image": {"weight": 0.3}}, "candidates": {"max_candidates": 60}}
    ev._set(cfg, ev._grid_key("image.weight"), 0)
    assert cfg["reranker"]["image"]["weight"] == 0
    assert cfg["reranker"]["explore"] == 0.5        # untouched
    assert "image" not in cfg                       # never lands at the root


def _snapshot(n_signals=10, n_pool=12):
    signals = [{"id": f"s{i}", "text": "cat", "tags": [], "media": []} for i in range(n_signals)]
    pool = [{"id": f"c{i}", "text": "dog", "tags": [], "media": []} for i in range(n_pool)]
    return {"signals": signals, "pool": pool}


def _unit(x, y):
    """Normalised vectors: the scorer assumes unit length (as the models produce)."""
    import numpy as np

    v = np.array([x, y], dtype=np.float32)
    return v / np.linalg.norm(v)


def test_evaluate_rewards_matching_positives():
    np = pytest.importorskip("numpy")
    snap = _snapshot()
    text_vecs = {it["id"]: _unit(1.0, 0.0) for it in snap["signals"]}   # profile + positives match
    for i, it in enumerate(snap["pool"]):                              # pool unrelated, distinct scores
        text_vecs[it["id"]] = _unit(0.1 * (i + 1), 1.0)

    cfg = {
        "reranker": {"model": "fake", "top_k": 1, "explore": 0.0, "text_weight": 1.0,
                     "image": {"enabled": False, "weight": 0.0}},
        "rank": {"top_n": 3},
        "candidates": {"max_candidates": 12},
        "profile": {"max_items": 7},
    }
    m = ev.evaluate(cfg, snap, np, text_vecs, {}, seeds=(0, 1))

    assert m["sep_auc"] == 1.0
    assert m["sep_recall"] == 1.0
    assert m["loo_hit"] == 1.0
    assert m["overlap"] == 1.0       # sampling order must not change the pick set
    assert m["text_coverage"] == 12
    assert len(m["picked"]) == 3


def test_evaluate_flags_a_constant_config_as_uninformative():
    np = pytest.importorskip("numpy")
    snap = _snapshot()
    text_vecs = {it["id"]: np.array([1.0, 0.0], dtype=np.float32)
                 for it in snap["signals"] + snap["pool"]}
    cfg = {
        "reranker": {"model": "fake", "top_k": 1, "explore": 0.0, "text_weight": 1.0,
                     "image": {"enabled": False}},
        "rank": {"top_n": 3},
        "candidates": {"max_candidates": 12},
        "profile": {"max_items": 7},
    }
    m = ev.evaluate(cfg, snap, np, text_vecs, {}, seeds=(0, 1))
    # every candidate is identical -> z-scores collapse, AUC is a coin flip
    assert m["sep_auc"] == pytest.approx(0.5)


def test_stability_compares_item_ids_not_positions():
    """Same items in a different order must give overlap 1.0.

    Regression: overlap used positional indices, so shuffling the candidate
    sample made every configuration look unstable (0.33 in CI).
    """
    np = pytest.importorskip("numpy")
    signals = [{"id": f"s{i}", "text": "x", "tags": [], "media": []} for i in range(9)]
    pool = [{"id": f"c{i}", "text": "x", "tags": [], "media": []} for i in range(6)]
    text_vecs = {s["id"]: _unit(1.0, 0.0) for s in signals}
    # distinct pool vectors -> distinct scores, so the same top-k ids are picked
    for i, it in enumerate(pool):
        text_vecs[it["id"]] = _unit(1.0, 0.1 * (i + 1))

    cfg = {
        "reranker": {"model": "fake", "top_k": 1, "explore": 0.0, "text_weight": 1.0,
                     "image": {"enabled": False}},
        "rank": {"top_n": 3},
        "candidates": {"max_candidates": 6},     # whole pool, only the order changes
        "profile": {"max_items": 6},
    }
    m = ev.evaluate(cfg, {"signals": signals, "pool": pool}, np, text_vecs, {}, seeds=(0, 1, 2))
    assert m["overlap"] == 1.0
    assert [p["author"] for p in m["picked"]]  # report rows still resolved


def test_report_renders(tmp_path):
    rows = [{
        "label": "baseline",
        "metrics": {
            "sep_auc": 0.8, "sep_recall": 0.5, "sep_mrr": 0.4, "loo_hit": 0.3,
            "loo_mrr": 0.2, "overlap": 1.0, "text_coverage": 10, "image_coverage": 4,
            "n_candidates": 12, "n_pool": 20, "n_positives": 3,
            "picked": [{"author": "a@b", "source": "home", "text": "<cat>",
                        "text_z": 1.0, "image_z": None, "combined": 1.0}],
        },
    }]
    out = tmp_path / "report.html"
    ev.write_report(str(out), rows)
    html = out.read_text(encoding="utf-8")
    assert "baseline" in html and "&lt;cat&gt;" in html
