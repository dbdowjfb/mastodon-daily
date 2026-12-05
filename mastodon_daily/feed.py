"""Generate RSS feed + a small index page from accumulated items."""
import html
import json
import os
import re
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime

from .masto import strip_html

META_KEYS = ("guid", "title", "link", "pubDate", "description", "score", "source")


def make_item(c: dict, reason: str, score, feed_link=None) -> dict:
    title = f"@{c['author_acct']}: {strip_html(c['text'])[:60] or '(图片)'}"
    desc = f"<p>{html.escape(c['text'] or '')}</p>"
    tr = (c.get("translation") or "").strip()
    if tr and tr != (c.get("text") or "").strip():
        desc += f"<p>（译）{html.escape(tr)}</p>"
    media = c.get("media") or []
    alts = c.get("media_alt") or []
    first_alt = ""
    for i, u in enumerate(media[:4]):
        alt = (alts[i] if i < len(alts) else "").strip()
        a = f' alt="{html.escape(alt)}"' if alt else ""
        desc += f'<p><img src="{html.escape(u)}"{a} /></p>'
        if alt and not first_alt:
            first_alt = alt
    if first_alt:
        desc += f'<p class="img-alt">🖼 {html.escape(first_alt)}</p>'
    if c.get("url"):
        src = html.escape(c["url"])
        desc += f'<p>原文：<a href="{src}">{src}</a></p>'
    desc += (
        f"<p><small>推荐理由：{html.escape(reason or '')}"
        f" · 来源 {c['source']} · ♥{c['favourites']} ↻{c['reblogs']}</small></p>"
    )
    try:
        pub = parsedate_to_datetime(c["created_at"]).astimezone(timezone.utc)
    except Exception:
        pub = datetime.now(timezone.utc)
    return {
        "guid": c["id"],
        "title": title,
        "link": feed_link or c["url"],
        "source_url": c["url"],
        "pubDate": format_datetime(pub),
        "description": desc,
        "score": score,
        "source": c["source"],
    }


def load_items(path: str):
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


def merge_items(old, new, max_items):
    seen = set()
    merged = []
    for it in list(new) + list(old):
        g = it.get("guid")
        if not g or g in seen:
            continue
        seen.add(g)
        merged.append(it)
    merged.sort(key=lambda it: parsedate_to_datetime(it["pubDate"]), reverse=True)
    return merged[:max_items]


def _sort_key(it):
    try:
        return parsedate_to_datetime(it["pubDate"]).timestamp()
    except Exception:
        return 0


def render_feed_xml(cfg: dict, items) -> str:
    feed = cfg["feed"]
    rows = []
    for it in items:
        rows.append(
            "    <item>\n"
            f"      <title>{html.escape(it['title'])}</title>\n"
            f"      <link>{html.escape(it['link'])}</link>\n"
            f'      <guid isPermaLink="false">{html.escape(it["guid"])}</guid>\n'
            f"      <pubDate>{it['pubDate']}</pubDate>\n"
            f"      <description>{html.escape(it['description'])}</description>\n"
            "    </item>"
        )
    items_xml = "\n".join(rows)
    now = format_datetime(datetime.now(timezone.utc))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>{html.escape(feed['title'])}</title>
    <link>{html.escape(feed['link'])}</link>
    <description>{html.escape(feed['description'])}</description>
    <language>zh-cn</language>
    <lastBuildDate>{now}</lastBuildDate>
{items_xml}
  </channel>
</rss>
"""


def render_index_html(cfg: dict, items) -> str:
    feed = cfg["feed"]
    ver = datetime.now(timezone.utc).strftime("%Y%m%d%H%M")
    lis = []
    for it in items:
        lis.append(
            f'<li data-guid="{html.escape(it["guid"])}">'
            f'<a href="{html.escape(it["link"])}">{html.escape(it["title"])}</a>'
            f'<button class="fav" data-id="{html.escape(it["guid"])}" title="favourite">♥</button>'
            f'<div class="meta">{it["pubDate"][:16]} · {html.escape(it["source"])}'
            f' · score {html.escape(str(it.get("score","")))}</div>'
            f'<div class="desc">{it["description"]}</div></li>'
        )
    return f"""<!doctype html>
<html lang="zh-cn"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(feed['title'])}</title>
<style>
 body{{max-width:720px;margin:2rem auto;padding:0 1rem;font:15px/1.6 system-ui,sans-serif;color:#222}}
 h1{{font-size:1.3rem}} a{{color:#1a73e8;text-decoration:none}} a:hover{{text-decoration:underline}}
 ul{{list-style:none;padding:0}} li{{padding:1rem 0;border-bottom:1px solid #eee;position:relative}}
 .meta{{color:#888;font-size:.8rem;margin:.2rem 0}} .desc img{{max-width:100%;border-radius:6px;margin-top:.4rem}}
 .img-alt{{color:#888;font-size:.85rem;margin:-.2rem 0 .6rem}}
 .sub a{{font-size:.9rem}}
 #bar{{display:flex;gap:.6rem;align-items:center;flex-wrap:wrap;padding:.6rem 0;border-bottom:1px solid #eee;margin-bottom:1.2rem}}
 #bar button,.btn{{font:inherit;padding:.2rem .7rem;border:1px solid #ccc;border-radius:6px;background:#fafafa;cursor:pointer;color:#222;text-decoration:none}}
 #bar button:disabled{{opacity:.5;cursor:default}}
 #status{{color:#888;font-size:.85rem}}
 h2{{font-size:1rem;margin:1.6rem 0 .2rem}}
 .tag{{font-weight:normal;font-size:.75rem;color:#fff;background:#666;border-radius:4px;padding:.05rem .4rem;vertical-align:middle}}
 .tag.gh{{background:#1f6feb}} .tag.local{{background:#0a7d4f}}
 button.fav{{position:absolute;right:0;top:1rem;border:none;background:none;cursor:pointer;font-size:1.1rem;color:#ccc}}
 button.fav.on{{color:#e0245e}}
</style></head><body>
<h1>{html.escape(feed['title'])}</h1>
<p class="sub">RSS: <a href="feed.xml">feed.xml</a> · {html.escape(feed['description'])} · 页面生成于 {ver}</p>
<div id="bar">
  <a id="login" class="btn" href="/api/auth/login">用 Mastodon 登录</a>
  <button id="refresh" hidden>本地刷新</button>
  <button id="logout" hidden>退出</button>
  <span id="status"></span>
</div>
<section id="local" hidden>
  <h2>本地刷新 <span class="tag local">浏览器内 · 仅本页</span></h2>
  <p class="sub">在浏览器里用轻量嵌入模型重排，不写回静态页面、不发布到 RSS、不触发 GitHub Actions；模型首次加载后会缓存。</p>
  <ul id="local-list"></ul>
</section>
<h2>定时推荐 <span class="tag gh">GitHub Actions · 已发布到 RSS</span></h2>
<p class="sub">每天由 GitHub Actions 用完整模型栈（文本 + 图像 + 翻译）生成，并发布到 <a href="feed.xml">feed.xml</a>。</p>
<ul>
{chr(10).join(lis)}
</ul>
<script src="app.js?v={ver}" defer></script>
<script type="module" src="local-refresh.js?v={ver}"></script>
</body></html>
"""


def prune_media(media_dir: str, items) -> int:
    """Delete mirrored files no longer referenced by any kept item (history grows otherwise)."""
    if not os.path.isdir(media_dir):
        return 0
    used = set()
    for it in items:
        for name in re.findall(r"/media/([A-Za-z0-9._-]+)", it.get("description") or ""):
            used.add(name)
    removed = 0
    for name in os.listdir(media_dir):
        if name not in used:
            try:
                os.remove(os.path.join(media_dir, name))
                removed += 1
            except OSError:
                pass
    return removed


def write_outputs(cfg: dict, items):
    out_dir = cfg["feed"]["output_dir"]
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "feed.xml"), "w", encoding="utf-8") as f:
        f.write(render_feed_xml(cfg, items))
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(render_index_html(cfg, items))
    prune_media(os.path.join(out_dir, "media"), items)
