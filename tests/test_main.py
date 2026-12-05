import json
from datetime import datetime, timedelta, timezone

import pytest

from mastodon_daily import main as m


def _status(i, text="hello", media=(), minutes=0):
    created = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {
        "id": str(i),
        "created_at": created,
        "content": f"<p>{text}</p>",
        "account": {"acct": f"u{i}", "display_name": f"U{i}"},
        "reblog": None,
        "media_attachments": [
            {"preview_url": u, "url": u, "description": f"alt{i}"} for u in media
        ],
        "tags": [{"name": "cat"}],
        "language": "en",
        "favourites_count": 0,
        "reblogs_count": 0,
    }


class FakeMasto:
    def __init__(self, home=(), local=(), global_=()):
        self._home, self._local, self._global = list(home), list(local), list(global_)

    def home(self, limit):
        return self._home[:limit]

    def public(self, local=True, limit=10):
        return (self._local if local else self._global)[:limit]


def _cfg(**over):
    c = {
        "home_limit": 10,
        "local_limit": 10,
        "global_limit": 10,
        "source_quota": {"home": 2, "local": 1, "global": 1},
        "random_seed": 7,
        "window_hours": 48,
        "max_candidates": 10,
    }
    c.update(over)
    return {"candidates": c}


def test_source_quota_is_enforced():
    m_ = FakeMasto(home=[_status(i) for i in range(5)],
                   local=[_status(i) for i in range(10, 15)],
                   global_=[_status(i) for i in range(20, 25)])
    out, pool = m.collect_candidates(m_, _cfg(), set())
    by_src = {}
    for it in out:
        by_src[it["source"]] = by_src.get(it["source"], 0) + 1
    assert by_src == {"home": 2, "local": 1, "global": 1}
    assert len(pool) == 4


def test_seed_makes_sampling_deterministic():
    m_ = FakeMasto(home=[_status(i) for i in range(12)])
    cfg = _cfg(source_quota={"home": 12}, random_seed=7)
    a, _ = m.collect_candidates(m_, cfg, set())
    b, _ = m.collect_candidates(m_, cfg, set())
    assert [x["id"] for x in a] == [x["id"] for x in b]

    cfg2 = _cfg(source_quota={"home": 12}, random_seed=8)
    c, _ = m.collect_candidates(m_, cfg2, set())
    assert [x["id"] for x in c] != [x["id"] for x in a]   # different seed -> different order


def test_engaged_and_already_recommended_are_skipped():
    m_ = FakeMasto(home=[_status(1), _status(2), _status(3)])
    out, _ = m.collect_candidates(m_, _cfg(), {"1"}, {"2"})
    assert [x["id"] for x in out] == ["3"]


def test_old_and_empty_posts_are_skipped():
    m_ = FakeMasto(home=[_status(1, minutes=60 * 72), _status(2, text="")])
    out, _ = m.collect_candidates(m_, _cfg(), set())
    assert out == []


def test_media_only_post_is_kept_and_alt_is_preserved():
    m_ = FakeMasto(home=[_status(1, text="", media=["https://x/1.jpg"])])
    out, _ = m.collect_candidates(m_, _cfg(), set())
    assert out[0]["media"] == ["https://x/1.jpg"]
    assert out[0]["media_alt"] == ["alt1"]


def test_snapshot_roundtrip(tmp_path):
    cfg = {"profile": {"max_items": 3}, "candidates": {}, "reranker": {}, "rank": {}}
    signals = [_status(1)]
    pool = [_status(2)]
    path = tmp_path / "snap" / "s.json"
    m.write_snapshot(str(path), cfg, signals, pool)
    snap = json.loads(path.read_text(encoding="utf-8"))
    assert snap["signals"][0]["id"] == "1"
    assert snap["pool"][0]["id"] == "2"
    assert snap["settings"]["profile"] == {"max_items": 3}


def test_debug_scores_are_written(tmp_path):
    np = pytest.importorskip("numpy")
    scores = {
        "combined": np.array([0.9, np.nan]),
        "text": np.array([0.8, np.nan]),
        "image": np.array([np.nan, np.nan]),
        "text_z": np.array([1.0, np.nan]),
        "image_z": np.array([np.nan, np.nan]),
        "has_text": np.array([True, False]),
        "has_image": np.array([False, False]),
    }
    cands = [{"id": "a", "source": "home", "author_acct": "x", "language": "en"},
             {"id": "b", "source": "home", "author_acct": "y", "language": "en"}]
    path = m.write_debug(scores, cands, {0}, out_dir=str(tmp_path))
    lines = [json.loads(x) for x in open(path, encoding="utf-8")]
    assert lines[0]["picked"] is True and lines[0]["combined"] == 0.9
    assert lines[1]["combined"] is None


def test_strip_drops_local_fields():
    assert m._strip({"id": 1, "_image_paths": ["/tmp/x"]}) == {"id": 1}
