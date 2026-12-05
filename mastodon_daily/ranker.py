"""LLM-as-reranker: fallback heuristic when LLM unavailable."""
import json
import re
import time

import requests


def _log(*a):
    print("[masto-daily]", *a, flush=True)


def _clip(t: str, n: int = 40) -> str:
    t = (t or "").replace("\n", " ").strip()
    return t if len(t) <= n else t[:n] + "…"


def build_messages(profile, candidates, top_n):
    prof_lines = []
    for i, p in enumerate(profile[:5]):
        t = _clip(p.get("text", ""))
        prof_lines.append(f"P{i}: {t or '(图)'}")
    cand_lines = []
    for i, c in enumerate(candidates[:15]):
        t = _clip(c.get("text", ""))
        cand_lines.append(f"C{i}: {t or '(图)'}")
    prompt = (
        f'返回严格JSON，格式：{{"picks":[{{"index":0,"score":9.0,"reason":"x"}}]}}。\n'
        f"兴趣样例:\n{chr(10).join(prof_lines)}\n"
        f"候选:\n{chr(10).join(cand_lines)}\n"
        f"选最多{top_n}条最符合兴趣，按兴趣从高到低排序。"
    )
    return [{"role": "user", "content": prompt}]


def parse_picks(text: str):
    if not text:
        return []
    t = text
    s = t.find("{")
    e = t.rfind("}")
    if s < 0 or e <= s:
        return []
    try:
        data = json.loads(t[s : e + 1])
    except Exception:
        return []
    picks = data.get("picks") or []
    res = []
    for p in picks:
        if isinstance(p, dict) and "index" in p:
            res.append({"index": p["index"], "score": p.get("score"), "reason": p.get("reason") or ""})
    return res


_ZW = re.compile(r"[\s\u200b\u200c\u200d\ufeff]+")
_WORD = re.compile(r"[A-Za-z\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af\u0400-\u04ff]")


def _same(a: str, b: str) -> bool:
    return _ZW.sub("", a or "") == _ZW.sub("", b or "")


def _has_words(s: str) -> bool:
    return bool(_WORD.search(s or ""))


def _translate_call(llm_cfg, texts, strict=False, retries=3):
    base = (llm_cfg.get("base_url") or "https://api.deepseek.com").rstrip("/")
    lines = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(texts))
    ask = (
        "把下面每条文本翻译成简体中文。"
        if not strict
        else "把下面每条文本翻译成简体中文；即使很短或看起来无需翻译，也必须给出中文译文，严禁原样照抄。"
    )
    prompt = (
        f"{ask}URL、#话题、:emoji: 保留原样，其余文字翻译。"
        f'只输出 JSON，格式 {{"translations":["第1条译文","第2条译文",...]}}，'
        f"共 {len(texts)} 条，顺序与输入一致。\n{lines}"
    )
    payload = {
        "model": llm_cfg.get("model") or "deepseek-flash",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": llm_cfg.get("max_tokens", 6000),
        "response_format": {"type": "json_object"},
    }
    url = f"{base}/chat/completions"
    headers = {
        "Authorization": f"Bearer {llm_cfg.get('api_key')}",
        "Content-Type": "application/json",
    }
    r = None
    last = None
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=120)
            r.raise_for_status()
            break
        except Exception as e:
            resp = getattr(e, "response", None)
            status = getattr(resp, "status_code", None)
            body = ""
            try:
                body = (resp.text or "")[:200] if resp is not None else ""
            except Exception:
                body = ""
            last = f"{type(e).__name__}: {e}" + (f" body={body}" if body else "")
            if attempt + 1 < attempts and status in (429, 500, 502, 503, 504):
                time.sleep(1.0 * (attempt + 1))
    else:
        raise RuntimeError(f"translate request failed after {attempts} attempt(s): {last}")
    msg = r.json()["choices"][0]["message"]
    content = (msg.get("content") or msg.get("reasoning_content") or "").strip()
    s, e = content.find("{"), content.rfind("}")
    data = json.loads(content[s : e + 1]) if 0 <= s < e else {}
    tr = data.get("translations")
    tr = tr if isinstance(tr, list) else []
    return [
        tr[i] if i < len(tr) and isinstance(tr[i], str) and tr[i].strip() else ""
        for i in range(len(texts))
    ]


def _translate_chunk(llm_cfg, texts, out, strict=False, depth=0):
    """Translate one chunk; on failure split it in half and retry (up to `depth`)."""
    try:
        out.extend(_translate_call(llm_cfg, texts, strict=strict))
    except Exception as e:
        if len(texts) > 1 and depth < 4:
            _log(f"translate: {len(texts)} text(s) failed ({e}); splitting")
            mid = len(texts) // 2
            _translate_chunk(llm_cfg, texts[:mid], out, strict, depth + 1)
            _translate_chunk(llm_cfg, texts[mid:], out, strict, depth + 1)
        else:
            _log(f"translate: giving up on {len(texts)} text(s): {e}")
            out.extend([""] * len(texts))


def translate_to_zh(llm_cfg: dict, texts):
    """Translate texts into Simplified Chinese; untranslatable entries come back as-is.

    Batches the request, splits failing batches, then retries entries that came back
    empty or identical to the source (the model sometimes echoes short/emoji/URL text).
    """
    texts = list(texts or [])
    if not texts or not llm_cfg.get("api_key"):
        return texts

    out = []
    for i in range(0, len(texts), 16):
        _translate_chunk(llm_cfg, texts[i : i + 16], out)

    retry = [i for i, t in enumerate(texts) if _has_words(t) and (not out[i] or _same(out[i], t))]
    if retry:
        res = []
        _translate_chunk(llm_cfg, [texts[i] for i in retry], res, strict=True)
        for j, i in enumerate(retry):
            if j < len(res) and res[j] and not _same(res[j], texts[i]):
                out[i] = res[j]

    n_ok = sum(1 for i in range(len(texts)) if out[i] and not _same(out[i], texts[i]))
    _log(f"translate: {n_ok}/{len(texts)} succeeded")
    return [out[i] if out[i] else texts[i] for i in range(len(texts))]


# NLLB wants FLORES-200 codes, while Mastodon reports ISO-639-1 (often just the
# language). Unknown codes are skipped instead of being forced through English,
# which would produce garbage.
_NLLB_LANG = {
    "en": "eng_Latn", "ja": "jpn_Jpan", "ko": "kor_Hang", "zh": "zho_Hans",
    "de": "deu_Latn", "fr": "fra_Latn", "es": "spa_Latn", "ru": "rus_Cyrl",
    "pt": "por_Latn", "it": "ita_Latn", "id": "ind_Latn", "th": "tha_Thai",
    "vi": "vie_Latn", "ar": "arb_Arab", "nl": "nld_Latn", "pl": "pol_Latn",
    "tr": "tur_Latn", "uk": "ukr_Cyrl", "sv": "swe_Latn", "fi": "fin_Latn",
    "cs": "ces_Latn", "el": "ell_Grek", "he": "heb_Hebr", "fa": "pes_Arab",
    "hi": "hin_Deva", "ms": "zsm_Latn", "fil": "tgl_Latn", "tl": "tgl_Latn",
    "no": "nob_Latn", "nb": "nob_Latn", "da": "dan_Latn", "hu": "hun_Latn",
    "ro": "ron_Latn", "ca": "cat_Latn", "et": "est_Latn", "lt": "lit_Latn",
    "lv": "lvs_Latn", "sk": "slk_Latn", "sl": "slv_Latn", "hr": "hrv_Latn",
    "sr": "srp_Cyrl", "bg": "bul_Cyrl", "is": "isl_Latn", "ga": "gle_Latn",
    "af": "afr_Latn", "sw": "swh_Latn", "ur": "urd_Arab", "bn": "ben_Beng",
}

_NLLB_TARGET = "zho_Hans"
_NLLB = {}  # model_id -> (tokenizer, model)


def _nllb_lang(code) -> str:
    """ISO-639-1 (or 'ja-JP') -> FLORES-200 code, or '' when unsupported."""
    key = (code or "").strip().lower().replace("_", "-").split("-")[0]
    return _NLLB_LANG.get(key, "")


def _load_nllb(model_id: str):
    """Lazy-load a local seq2seq translation model (cached per process)."""
    if model_id not in _NLLB:
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

        tok = AutoTokenizer.from_pretrained(model_id)
        model = AutoModelForSeq2SeqLM.from_pretrained(model_id)
        model.eval()
        _NLLB[model_id] = (tok, model)
    return _NLLB[model_id]


def translate_local(tcfg: dict, texts, langs=None):
    """Translate into Chinese with a local NLLB model: free, offline, no API key.

    Groups texts by source language (NLLB enforces one `src_lang` per call) and
    decodes greedily (beam 1) because these are short posts. Returns None when
    the model cannot be loaded, so `translate()` can fall back to the API.
    """
    texts = list(texts or [])
    if not texts:
        return []
    langs = list(langs or [])
    model_id = tcfg.get("model") or "facebook/nllb-200-distilled-600M"
    target = tcfg.get("target") or _NLLB_TARGET
    batch = max(1, _int_opt(tcfg, "batch", 8))
    max_chars = _int_opt(tcfg, "max_chars", 800)
    try:
        tok, model = _load_nllb(model_id)
        import torch
    except Exception as e:
        _log(f"translate: local model unavailable ({e})")
        return None

    out = [""] * len(texts)
    groups = {}
    for i, t in enumerate(texts):
        code = _nllb_lang(langs[i] if i < len(langs) else "")
        if code and (t or "").strip():
            groups.setdefault(code, []).append(i)

    forced = tok.convert_tokens_to_ids(target)
    for code, idxs in groups.items():
        tok.src_lang = code
        for k in range(0, len(idxs), batch):
            chunk = idxs[k : k + batch]
            src = [(texts[i] or "")[:max_chars] for i in chunk]
            try:
                enc = tok(src, return_tensors="pt", padding=True, truncation=True, max_length=512)
                with torch.no_grad():
                    gen = model.generate(
                        **enc, forced_bos_token_id=forced, max_new_tokens=256, num_beams=1
                    )
                dec = tok.batch_decode(gen, skip_special_tokens=True)
            except Exception as e:
                _log(f"translate: local batch ({code}) failed: {e}")
                continue
            for i, tr in zip(chunk, dec):
                out[i] = (tr or "").strip()

    n_ok = sum(1 for i, t in enumerate(texts) if out[i] and not _same(out[i], t))
    _log(f"translate: {n_ok}/{len(texts)} succeeded (local {model_id.split('/')[-1]})")
    return [out[i] if out[i] else texts[i] for i in range(len(texts))]


def translate(cfg: dict, texts, langs=None):
    """Translate to Simplified Chinese using the free local model by default.

    `translate.provider: local` (default) needs no API key; if the model cannot
    be loaded it falls back to the OpenAI-compatible `llm.*` endpoint when one is
    configured, otherwise the text comes back unchanged.
    """
    tcfg = (cfg or {}).get("translate") or {}
    provider = (tcfg.get("provider") or "local").strip().lower()
    if provider == "local":
        out = translate_local(tcfg, texts, langs)
        if out is not None:
            return out
        _log("translate: falling back to the configured API")
    return translate_to_zh((cfg or {}).get("llm") or {}, texts)


def _candidate_text(c: dict) -> str:
    """Text used for embedding: original + (optional) pre-ranking Chinese translation + tags."""
    parts = []
    t = (c.get("text") or "").strip()
    if t:
        parts.append(t)
    zh = (c.get("text_zh") or "").strip()
    if zh and zh != t:
        parts.append(zh)
    tags = " ".join(c.get("tags") or [])
    if tags:
        parts.append(tags)
    return " ".join(parts).strip()


def _rank_heuristic(candidates, top_n: int):
    picks = []
    keywords = ["猫", "cat", "ねこ", "にゃ", "萌", "可愛い", "cute"]
    for i, c in enumerate(candidates[:40]):
        txt = (c.get("text") or "").lower()
        if any(k in txt or k in c.get("author_acct", "") for k in keywords) or c.get("media"):
            picks.append({"index": i, "score": 9.5 - len(picks) * 0.1, "reason": "偏好匹配（图/猫相关）"})
        if len(picks) >= top_n:
            break
    if len(picks) < top_n:
        for i in range(len(candidates)):
            if not any(p["index"] == i for p in picks):
                picks.append({"index": i, "score": 8.0, "reason": "多样性推荐"})
            if len(picks) >= top_n:
                break
    return picks


def _encode(model, texts, cfg):
    kw = {"normalize_embeddings": True, "show_progress_bar": False}
    kw.update(cfg.get("encode_kwargs") or {})
    return model.encode(texts, **kw)


def _zscore(vals, np):
    if not np.any(~np.isnan(vals)):
        return np.zeros_like(vals)
    m, s = np.nanmean(vals), np.nanstd(vals)
    if not np.isfinite(s) or s == 0:
        return np.zeros_like(vals)
    return (vals - m) / s


def _encode_images(model, paths, np):
    """Encode image files, skipping any that fail to load.

    Returns (vectors, positions) where positions indexes into `paths` for the
    images that made it through, so callers can map scores back even when the
    same local file is shared by several posts. Returns (None, []) when nothing
    could be read: one corrupt file must not kill the whole image modality.
    """
    from PIL import Image

    imgs, kept = [], []
    for i, p in enumerate(paths):
        try:
            imgs.append(Image.open(p).convert("RGB"))
            kept.append(i)
        except Exception:
            continue
    if not imgs:
        return None, []
    vecs = np.asarray(
        model.encode(imgs, normalize_embeddings=True, show_progress_bar=False, batch_size=16)
    )
    return vecs, kept


def _num_opt(cfg, key, default, cast=float):
    """Read a numeric option, treating a missing/blank value as `default`.

    Explicit 0/0.0 is honoured (so `explore: 0` or `weight: 0` really disables).
    """
    v = cfg.get(key, default)
    if v is None or v == "":
        return cast(default)
    try:
        return cast(v)
    except (TypeError, ValueError):
        return cast(default)


def _int_opt(cfg, key, default):
    return _num_opt(cfg, key, default, int)


def prepare_images(profile, candidates, img_cfg) -> dict:
    """Download the images used by the image modality; returns {url: local_path}.

    Profile items contribute their first `max_images_per_post` images (capped by
    `max_profile_images`). Candidates are capped by `max_images`, and posts with
    no text are served first: text-heavy posts already rank on text, so the
    scarce image budget goes where it adds information. Paths land in each
    item's `_image_paths`; failures simply leave an item text-only.
    """
    from .masto import cache_media

    per = max(1, _int_opt(img_cfg, "max_images_per_post", 1))
    timeout = _int_opt(img_cfg, "timeout", 20)
    prof_cap = _int_opt(img_cfg, "max_profile_images", 30)
    cand_cap = _int_opt(img_cfg, "max_images", 60)

    def _urls(items, cap):
        if cap <= 0:
            return []
        out, seen = [], set()
        for it in items:
            for u in (it.get("media") or [])[:per]:
                if u and u not in seen:
                    seen.add(u)
                    out.append(u)
                    if len(out) >= cap:
                        return out
        return out

    no_text = [c for c in candidates if not (c.get("text") or "").strip()]
    with_text = [c for c in candidates if (c.get("text") or "").strip()]
    urls = _urls(profile, prof_cap) + _urls(no_text + with_text, cand_cap)

    paths = cache_media(urls, timeout=timeout)
    for it in list(profile) + list(candidates):
        it["_image_paths"] = [
            paths[u] for u in (it.get("media") or [])[:per] if u in paths
        ]
    return paths


def _maxsim_scores(prof_vecs, cand_vecs, np, k: int = 3, explore: float = 0.2):
    """Top-k MaxSim over profile documents + a LinUCB-style exploration bonus.

    Used identically for the text and the image modality so their z-scores mean
    the same thing: relevance to the closest k interest samples, plus a bonus
    for candidates that sit in sparsely covered directions (novelty).

    Rows that are entirely NaN (an item without that modality) are dropped:
    they would otherwise poison `prof.T @ prof` and silently blank the whole
    modality — which is exactly how an evaluation can disagree with production.
    """
    prof_vecs = prof_vecs[~np.isnan(prof_vecs).all(axis=1)]
    if prof_vecs.shape[0] == 0:
        return np.full(cand_vecs.shape[0], np.nan)
    sim = cand_vecs @ prof_vecs.T                       # [N, M]
    kk = min(max(1, int(k)), sim.shape[1])
    sim_score = np.mean(np.sort(sim, axis=1)[:, -kk:], axis=1)
    d = prof_vecs.shape[1]
    a_inv = np.linalg.inv(prof_vecs.T @ prof_vecs + np.eye(d))
    bonus = np.sqrt(np.maximum(np.sum((cand_vecs @ a_inv) * cand_vecs, axis=1), 0.0))
    return sim_score + float(explore) * bonus


def _modality_scores(prof_vecs, cand_vecs, np, k: int, explore: float):
    """Score one modality; rows of `cand_vecs` that are all-NaN score as NaN.

    `prof_vecs` is [M, D] or None. `cand_vecs` is [N, D] with NaN rows marking
    items that have no text/image, so callers do not need index bookkeeping.
    """
    out = np.full(cand_vecs.shape[0], np.nan)
    if prof_vecs is None or prof_vecs.shape[0] == 0 or not cand_vecs.size:
        return out
    has = ~np.isnan(cand_vecs).all(axis=1)
    if not has.any():
        return out
    out[has] = _maxsim_scores(prof_vecs, cand_vecs[has], np, k, explore)
    return out


def score_vectors(prof_t, cand_t, prof_i, cand_i, cfg, np):
    """Combine the text and image modalities into one score per candidate.

    Shared by production ranking and by `mastodon_daily.eval`, so an offline
    number always describes the code that actually ships. Returns raw scores,
    z-scores and the combined score (NaN where no modality applied), plus the
    weights that were used. A modality is skipped when its candidate matrix is
    None; otherwise rows that are all-NaN mean "this item lacks that modality".
    """
    top_k = _int_opt(cfg, "top_k", 3)
    explore = _num_opt(cfg, "explore", 0.2)
    img_cfg = cfg.get("image") or {}

    n = cand_t.shape[0] if cand_t is not None else (cand_i.shape[0] if cand_i is not None else 0)
    empty_t = cand_t if cand_t is not None else np.full((n, 1), np.nan)
    empty_i = cand_i if cand_i is not None else np.full((n, 1), np.nan)

    ts = _modality_scores(prof_t, empty_t, np, top_k, explore)
    is_ = _modality_scores(prof_i, empty_i, np, top_k, explore)
    has_t, has_i = ~np.isnan(ts), ~np.isnan(is_)

    alpha = _num_opt(cfg, "text_weight", 0.7) if has_t.any() else 0.0
    beta = _num_opt(img_cfg, "weight", 0.3) if has_i.any() else 0.0
    zt, zi = _zscore(ts, np), _zscore(is_, np)
    combined = np.full(len(ts), np.nan)
    total = alpha + beta
    if total > 0:
        both = has_t & has_i
        combined[both] = (alpha * zt[both] + beta * zi[both]) / total
        combined[has_t & ~has_i] = zt[has_t & ~has_i]
        combined[~has_t & has_i] = zi[~has_t & has_i]

    return {
        "text": ts,
        "image": is_,
        "text_z": zt,
        "image_z": zi,
        "combined": combined,
        "alpha": alpha,
        "beta": beta,
        "has_text": has_t,
        "has_image": has_i,
    }


def _text_matrix(model, texts, cfg, np, rows):
    """Embed `texts` with an already-loaded model, optionally scattered into [rows, D].

    Without `rows` the raw [len(texts), D] matrix is returned. With it, missing
    texts (empty strings) become all-NaN rows so downstream scoring can skip them.
    """
    idx = [i for i, t in enumerate(texts) if t]
    if not idx:
        return None
    vecs = np.asarray(_encode(model, [texts[i] for i in idx], cfg))
    if rows is None:
        return vecs
    out = np.full((rows, vecs.shape[1]), np.nan, dtype=vecs.dtype)
    out[idx] = vecs
    return out


def _rank_embeddings(profile, candidates, top_n: int, cfg, debug=None):
    """Rank candidates by text and (optionally) image similarity to the profile.

    Both modalities use the same scorer (`_maxsim_scores`: Top-k MaxSim + a
    LinUCB exploration bonus) and are z-scored within the modality, so the
    configured weights compare like with like. Posts with only one modality use
    that modality alone; posts with neither are left for the diversity fill.
    Returns None so the caller can fall back to the heuristic when embeddings
    are unavailable (missing deps, model download failure, ...). When `debug`
    is a dict it is filled in-place with per-component scores for logging.
    """
    if not cfg or not cfg.get("enabled", True) or not candidates:
        return None

    prof_texts = [t for t in (_candidate_text(p) for p in profile) if t]

    img_cfg = cfg.get("image") or {}
    img_on = bool(img_cfg.get("enabled", False))
    per = max(1, _int_opt(img_cfg, "max_images_per_post", 1))
    prof_paths = []
    if img_on:
        for p in profile:
            prof_paths.extend((p.get("_image_paths") or [])[:per])
        prof_paths = prof_paths[: _int_opt(img_cfg, "max_profile_images", 30)]

    if not prof_texts and not prof_paths:
        return None
    try:
        import numpy as np
        from sentence_transformers import SentenceTransformer
    except Exception:
        return None

    pv = cv = None
    if prof_texts:
        try:
            tm = SentenceTransformer(cfg["model"], trust_remote_code=bool(cfg.get("trust_remote_code", True)))
            pv = _text_matrix(tm, prof_texts, cfg, np, None)
            cand_texts = [_candidate_text(c) for c in candidates]
            cv = _text_matrix(tm, cand_texts, cfg, np, len(candidates))
        except Exception:
            pv = cv = None

    pv_img = cv_img = None
    if img_on and prof_paths:
        try:
            im = SentenceTransformer(img_cfg["model"])
            pv_img, _ = _encode_images(im, prof_paths, np)
            cand_idx, cand_paths = [], []
            for i, c in enumerate(candidates):
                ip = (c.get("_image_paths") or [])[:per]
                if ip:
                    cand_idx.append(i)
                    cand_paths.append(ip[0])
            if pv_img is not None and cand_paths:
                vecs, kept = _encode_images(im, cand_paths, np)
                if vecs is not None:
                    cv_img = np.full((len(candidates), pv_img.shape[1]), np.nan, dtype=vecs.dtype)
                    for r, j in enumerate(kept):
                        cv_img[cand_idx[j]] = vecs[r]
        except Exception as e:
            _log(f"image scoring skipped: {e}")
            pv_img = cv_img = None

    comp = score_vectors(pv, cv, pv_img, cv_img, cfg, np)
    combined, ts = comp["combined"], comp["text"]
    has_t, has_i = comp["has_text"], comp["has_image"]
    _log(f"score coverage: text {int(has_t.sum())}/{len(candidates)}, image {int(has_i.sum())}/{len(candidates)}")
    if debug is not None:
        debug.update(comp)
        debug["n"] = len(candidates)
    if not has_t.any() and not has_i.any():
        return None

    beta = comp["beta"]
    order = np.argsort(np.where(np.isnan(combined), -np.inf, combined))[::-1]
    picks = []
    for i in order:
        if len(picks) >= top_n or np.isnan(combined[i]):
            break
        if has_i[i] and beta:
            tag = "（文本+图）" if has_t[i] else "（图）"
            reason = f"画像相似度 {combined[i]:.2f}{tag}"
        else:
            reason = f"画像相似度 {ts[i]:.2f}"
        picks.append({"index": int(i), "score": round(float(combined[i]), 4), "reason": reason})
    if len(picks) < top_n:
        for i in order:
            if len(picks) >= top_n:
                break
            if any(p["index"] == int(i) for p in picks):
                continue
            picks.append({"index": int(i), "score": None, "reason": "多样性补位"})
    return picks


def rank(llm_cfg: dict, profile, candidates, top_n: int, reranker_cfg=None, debug=None):
    picks = _rank_embeddings(profile, candidates, top_n, reranker_cfg, debug=debug)
    if picks is None:
        picks = _rank_heuristic(candidates, top_n)
    return picks
