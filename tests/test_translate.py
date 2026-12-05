import json

from mastodon_daily import ranker


class _Resp:
    def __init__(self, content):
        self._content = content

    def raise_for_status(self):
        pass

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


def _obj(translations):
    return "```json\n" + json.dumps({"translations": translations}, ensure_ascii=False) + "\n```"


def _patch(monkeypatch, handler):
    def post(url, **kwargs):
        return handler(kwargs["json"]["messages"][0]["content"])

    monkeypatch.setattr(ranker.requests, "post", post)


def test_no_api_key_passthrough():
    texts = ["a", "b"]
    assert ranker.translate_to_zh({}, texts) == texts
    assert ranker.translate_to_zh({"api_key": ""}, texts) == texts


def test_retry_fixes_empty_and_echoed(monkeypatch):
    texts = ["猫が好き", "This is how you relax, right? #cat", "🦆🦆", "RE: https://x/y"]

    def handler(prompt):
        if "严禁原样照抄" in prompt:
            return _Resp(_obj(["喜欢猫", "这是你放松的方式，对吧？"]))
        return _Resp(_obj(["", texts[1], texts[2]]))  # empty + echoed

    _patch(monkeypatch, handler)
    out = ranker.translate_to_zh({"api_key": "k"}, texts)
    assert out[0] == "喜欢猫"
    assert out[1] == "这是你放松的方式，对吧？"
    assert out[2] == "🦆🦆"  # no word chars -> left as-is
    assert out[3] == texts[3]  # url only -> left as-is


def test_unparsable_response_returns_originals(monkeypatch):
    texts = ["こんにちは"]
    _patch(monkeypatch, lambda prompt: _Resp("sorry, no json here"))
    assert ranker.translate_to_zh({"api_key": "k"}, texts) == texts


def test_http_error_returns_originals(monkeypatch):
    texts = ["こんにちは"]

    def post(url, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(ranker.requests, "post", post)
    assert ranker.translate_to_zh({"api_key": "k"}, texts) == texts


def test_chunks_large_batches(monkeypatch):
    texts = [f"text{i}" for i in range(20)]
    calls = {"n": 0}

    def handler(prompt):
        calls["n"] += 1
        return _Resp(_obj([]))  # nothing translated -> originals

    _patch(monkeypatch, handler)
    out = ranker.translate_to_zh({"api_key": "k"}, texts)
    assert out == texts
    assert calls["n"] >= 2  # 16 + 4 chunks (plus retry pass)


# ---------------------------------------------------------------- local (free) path

class _FakeTok:
    def __init__(self):
        self.src_lang = ""
        self.batches = []

    def convert_tokens_to_ids(self, tok):
        self.target = tok
        return 42

    def __call__(self, src, **kw):
        self.batches.append((self.src_lang, list(src)))
        return {"texts": list(src), "src_lang": self.src_lang}

    def batch_decode(self, gen, skip_special_tokens=True):
        return [f"中文-{gen['src_lang']}-{i}" for i in range(len(gen["texts"]))]


class _FakeModel:
    def eval(self):
        return self

    def generate(self, **kw):
        assert kw["forced_bos_token_id"] == 42
        return {"texts": kw["texts"], "src_lang": kw["src_lang"]}


def test_nllb_language_codes():
    assert ranker._nllb_lang("ja") == "jpn_Jpan"
    assert ranker._nllb_lang("JA-JP") == "jpn_Jpan"
    assert ranker._nllb_lang("en") == "eng_Latn"
    assert ranker._nllb_lang("") == ""
    assert ranker._nllb_lang("und") == ""      # unknown: skip, never force through English


def test_translate_local_groups_by_language(monkeypatch):
    tok, model = _FakeTok(), _FakeModel()
    monkeypatch.setattr(ranker, "_load_nllb", lambda mid: (tok, model))

    texts = ["hello", "こんにちは", "????"]
    langs = ["en", "ja", "xx"]
    out = ranker.translate_local({"model": "fake", "batch": 4}, texts, langs)

    assert out[0].startswith("中文-eng_Latn")
    assert out[1].startswith("中文-jpn_Jpan")
    assert out[2] == "????"                    # unsupported language: untouched
    assert [c[0] for c in tok.batches] == ["eng_Latn", "jpn_Jpan"]  # one group per language


def test_translate_prefers_local_and_never_calls_the_api(monkeypatch):
    monkeypatch.setattr(ranker, "translate_local", lambda tcfg, texts, langs=None: [f"L:{t}" for t in texts])

    def boom(*a, **k):
        raise AssertionError("API must not be used when local translation works")

    monkeypatch.setattr(ranker, "translate_to_zh", boom)
    out = ranker.translate({"translate": {"provider": "local"}}, ["a", "b"], ["en", "en"])
    assert out == ["L:a", "L:b"]


def test_translate_falls_back_to_api_when_local_model_missing(monkeypatch):
    monkeypatch.setattr(ranker, "translate_local", lambda tcfg, texts, langs=None: None)
    monkeypatch.setattr(ranker, "translate_to_zh", lambda llm, texts: [f"API:{t}" for t in texts])
    out = ranker.translate({"translate": {"provider": "local"}, "llm": {}}, ["a"])
    assert out == ["API:a"]


def test_translate_api_provider(monkeypatch):
    monkeypatch.setattr(ranker, "translate_to_zh", lambda llm, texts: ["A"])
    assert ranker.translate({"translate": {"provider": "api"}}, ["x"]) == ["A"]
