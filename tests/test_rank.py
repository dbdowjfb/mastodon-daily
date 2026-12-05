import sys
import types

import pytest

from mastodon_daily import ranker


def _fake_st(np):
    mod = types.ModuleType("sentence_transformers")

    class ST:
        def __init__(self, *a, **k):
            pass

        def encode(self, texts, **kw):
            out = []
            for t in texts:
                v = np.array([t.count("cat") + t.count("猫"), 1.0], float)
                out.append(v / (np.linalg.norm(v) or 1.0))
            return np.array(out)

    setattr(mod, "SentenceTransformer", ST)
    return mod


def test_heuristic_fallback_when_st_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    cands = [
        {"text": "hello", "media": [], "author_acct": "a", "tags": []},
        {"text": "猫 cat", "media": [], "author_acct": "b", "tags": []},
    ]
    picks = ranker.rank({}, [{"text": "cat"}], cands, 1, {"enabled": True, "model": "x"})
    assert picks[0]["reason"] in ("偏好匹配（图/猫相关）", "多样性推荐")


def test_disabled_uses_heuristic():
    cands = [{"text": "猫", "media": [], "author_acct": "a", "tags": []}]
    picks = ranker.rank({}, [{"text": "cat"}], cands, 1, {"enabled": False})
    assert picks and picks[0]["index"] == 0


def test_embeddings_rank_and_diversity_fill(monkeypatch):
    np = pytest.importorskip("numpy")
    monkeypatch.setitem(sys.modules, "sentence_transformers", _fake_st(np))

    profile = [{"text": "猫 cat"}]
    cands = [
        {"text": "bread recipe", "tags": [], "media": []},
        {"text": "猫が好き", "tags": ["猫"], "media": []},
        {"text": "", "tags": [], "media": ["http://x/1.jpg"]},  # media only
    ]
    picks = ranker.rank({}, profile, cands, 3, {"enabled": True, "model": "fake"})
    assert picks[0]["index"] == 1
    assert picks[0]["reason"].startswith("画像相似度")
    assert picks[-1]["index"] == 2 and picks[-1]["reason"] == "多样性补位"


def test_image_and_text_combined(monkeypatch, tmp_path):
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")

    cat = tmp_path / "cat.png"
    dog = tmp_path / "dog.png"
    Image.new("RGB", (100, 50)).save(cat)
    Image.new("RGB", (50, 100)).save(dog)

    mod = types.ModuleType("sentence_transformers")

    class ST:
        def __init__(self, *a, **k):
            pass

        def encode(self, items, **kw):
            out = []
            for x in items:
                if isinstance(x, str):  # text
                    v = np.array([x.count("cat") + x.count("猫"), 1.0], float)
                else:  # PIL image -> [w, h]
                    w, h = x.size
                    v = np.array([w, h], float)
                out.append(v / (np.linalg.norm(v) or 1.0))
            return np.array(out)

    setattr(mod, "SentenceTransformer", ST)
    monkeypatch.setitem(sys.modules, "sentence_transformers", mod)

    profile = [{"text": "cat", "_image_paths": [str(cat)]}]
    cands = [
        {"text": "", "tags": [], "media": [], "_image_paths": [str(cat)]},   # image matches
        {"text": "", "tags": [], "media": [], "_image_paths": [str(dog)]},   # image differs
        {"text": "hello cat", "tags": [], "media": [], "_image_paths": []},  # text only
    ]
    cfg = {"enabled": True, "model": "fake", "image": {"enabled": True, "model": "fake-img", "weight": 0.5}}
    picks = ranker.rank({}, profile, cands, 3, cfg)
    assert picks[0]["index"] == 0
    assert "（图）" in picks[0]["reason"]


def test_image_weight_controls_influence(monkeypatch, tmp_path):
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")

    cat = tmp_path / "cat.png"
    dog = tmp_path / "dog.png"
    Image.new("RGB", (100, 50)).save(cat)
    Image.new("RGB", (50, 100)).save(dog)

    mod = _fake_st(np)

    class ST:
        def __init__(self, *a, **k):
            pass

        def encode(self, items, **kw):
            out = []
            for x in items:
                if isinstance(x, str):
                    v = np.array([1.0, 0.0])          # every text looks identical
                else:
                    w, h = x.size
                    v = np.array([w, h], float)
                out.append(v / (np.linalg.norm(v) or 1.0))
            return np.array(out)

    mod.SentenceTransformer = ST
    monkeypatch.setitem(sys.modules, "sentence_transformers", mod)

    profile = [{"text": "anything", "_image_paths": [str(cat)]}]
    cands = [
        {"text": "a", "tags": [], "media": [], "_image_paths": [str(cat)]},
        {"text": "b", "tags": [], "media": [], "_image_paths": [str(dog)]},
    ]
    cfg = {"enabled": True, "model": "fake", "text_weight": 0.7,
           "image": {"enabled": True, "model": "fake-img", "weight": 0.3}}
    picks = ranker.rank({}, profile, cands, 2, cfg)
    assert picks[0]["index"] == 0
    assert "（文本+图）" in picks[0]["reason"]


def test_bad_image_file_does_not_kill_image_modality(monkeypatch, tmp_path):
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")

    good = tmp_path / "good.png"
    Image.new("RGB", (10, 10)).save(good)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")

    vecs, kept = ranker._encode_images(_ImgModel(np), [str(bad), str(good)], np)
    assert vecs is not None and len(vecs) == 1
    assert kept == [1]


class _ImgModel:
    """Minimal stand-in for a SentenceTransformer image encoder."""

    def __init__(self, np):
        self.np = np

    def encode(self, imgs, **kw):
        return self.np.array([[float(im.size[0]), float(im.size[1])] for im in imgs])


def test_prepare_images_caps_and_prefers_imageless_text(monkeypatch):
    seen = {}

    def fake_cache(urls, timeout=20, **kw):
        seen["urls"] = list(urls)
        return {u: "/tmp/" + u.rsplit("/", 1)[-1] for u in urls}

    monkeypatch.setattr("mastodon_daily.masto.cache_media", fake_cache)

    profile = [{"media": ["p1", "p2"], "media_alt": []}]
    cands = [
        {"text": "has text", "media": ["c1"], "media_alt": []},
        {"text": "", "media": ["c2"], "media_alt": []},
    ]
    img_cfg = {"enabled": True, "max_images_per_post": 1, "max_images": 10}
    paths = ranker.prepare_images(profile, cands, img_cfg)

    assert seen["urls"] == ["p1", "c2", "c1"]     # image-less post served first
    assert profile[0]["_image_paths"] == ["/tmp/p1"]   # only the first image (per_post=1)
    assert cands[1]["_image_paths"] == ["/tmp/c2"]
    assert list(paths) == seen["urls"]


def test_prepare_images_respects_candidate_cap(monkeypatch):
    def fake_cache(urls, timeout=20, **kw):
        return {u: "/tmp/" + u for u in urls}

    monkeypatch.setattr("mastodon_daily.masto.cache_media", fake_cache)
    cands = [{"text": "", "media": [f"u{i}"], "media_alt": []} for i in range(5)]
    ranker.prepare_images([], cands, {"max_images": 2, "max_images_per_post": 1})
    assert [c["_image_paths"] for c in cands] == [["/tmp/u0"], ["/tmp/u1"], [], [], []]


def test_zero_image_weight_keeps_text_only_scoring(monkeypatch, tmp_path):
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")

    img = tmp_path / "i.png"
    Image.new("RGB", (10, 10)).save(img)

    mod = types.ModuleType("sentence_transformers")

    class ST:
        def __init__(self, *a, **k):
            pass

        def encode(self, items, **kw):
            out = []
            for x in items:
                if isinstance(x, str):
                    v = np.array([x.count("cat") + 1.0, 1.0])
                else:
                    w, h = x.size
                    v = np.array([float(w), float(h)])
                out.append(v / (np.linalg.norm(v) or 1.0))
            return np.array(out)

    mod.SentenceTransformer = ST
    monkeypatch.setitem(sys.modules, "sentence_transformers", mod)

    profile = [{"text": "cat", "_image_paths": [str(img)]}]
    cands = [
        {"text": "cat please", "tags": [], "media": [str(img)], "_image_paths": [str(img)]},
        {"text": "dog", "tags": [], "media": [str(img)], "_image_paths": [str(img)]},
    ]
    cfg = {"enabled": True, "model": "fake", "text_weight": 1.0,
           "image": {"enabled": True, "model": "fake-img", "weight": 0}}
    picks = ranker.rank({}, profile, cands, 2, cfg)
    assert picks[0]["index"] == 0
    assert all("（图）" not in p["reason"] and "（文本+图）" not in p["reason"] for p in picks)
    assert all(not p["reason"].startswith("偏好匹配") for p in picks)  # embeddings, not heuristic


def test_num_opt_honours_explicit_zero():
    assert ranker._num_opt({"weight": 0}, "weight", 0.3) == 0.0
    assert ranker._num_opt({"weight": ""}, "weight", 0.3) == 0.3
    assert ranker._num_opt({}, "weight", 0.3) == 0.3
    assert ranker._int_opt({"max_images": None}, "max_images", 60) == 60


def test_nan_profile_rows_do_not_blank_a_modality():
    """A profile matrix with missing-modality rows must not poison the modality.

    Regression: `prof.T @ prof` turned the whole image score into NaN when the
    profile contained "no image" placeholder rows, so eval silently scored
    text-only while production used images.
    """
    np = pytest.importorskip("numpy")
    prof_i = np.array([[1.0, 0.0], [np.nan, np.nan], [0.0, 1.0]], dtype=np.float32)
    cand_i = np.array([[1.0, 0.0], [np.nan, np.nan], [0.0, 1.0]], dtype=np.float32)
    cfg = {"top_k": 2, "explore": 0.0, "text_weight": 0.7,
           "image": {"enabled": True, "weight": 0.3}}
    comp = ranker.score_vectors(None, None, prof_i, cand_i, cfg, np)
    assert int(comp["has_image"].sum()) == 2
    assert not np.isnan(comp["image"][0]) and not np.isnan(comp["image"][2])
