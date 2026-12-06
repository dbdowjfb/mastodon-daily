from mastodon_daily.feed import make_item

BASE = {
    "id": "1",
    "author_acct": "a@b",
    "source": "home",
    "url": "https://original/post",
    "favourites": 0,
    "reblogs": 0,
    "created_at": "Wed, 14 Oct 2026 10:00:00 GMT",
    "media": [],
}


def test_identical_translation_is_dropped():
    it = make_item(dict(BASE, text="なんかかく", translation="なんかかく"), "r", 1)
    assert "（译）" not in it["description"]


def test_distinct_translation_is_kept():
    it = make_item(dict(BASE, text="猫が好き", translation="喜欢猫"), "r", 1)
    assert "（译）喜欢猫" in it["description"]


def test_link_points_at_feed_and_no_raw_url_is_printed():
    it = make_item(dict(BASE, text="hi"), "r", 1, feed_link="https://app.example")
    assert it["link"] == "https://app.example"
    assert it["source_url"] == "https://original/post"
    # the text is plain text now; the only click target is the instance link
    assert "原文" not in it["description"]
    assert 'href="https://original/post"' not in it["description"]


def test_index_renders_plain_text_and_strips_legacy_source_links():
    from mastodon_daily.feed import render_index_html

    cfg = {"feed": {"title": "t", "link": "https://x", "description": "d"},
           "mastodon": {"base_url": "https://mas.to"}}
    it = make_item(dict(BASE, text="hi"), "r", 1, feed_link="https://x")
    it["description"] += '<p>原文：<a href="https://original/post">https://original/post</a></p>'
    page = render_index_html(cfg, [it])

    assert "原文：" not in page
    assert "https://original/post" not in page
    assert 'class="title"' not in page
    assert '<span class="who">@a@b</span>' in page
    assert "https://mas.to/web/statuses/1" in page


def test_link_defaults_to_source_without_feed_link():
    it = make_item(dict(BASE, text="hi"), "r", 1)
    assert it["link"] == "https://original/post"


def test_media_alt_comes_from_the_post_not_a_model():
    it = make_item(
        dict(BASE, text="", media=["https://x/1.jpg", "https://x/2.jpg"],
             media_alt=["一只猫", "一只狗"]),
        "r", 1,
    )
    assert 'alt="一只猫"' in it["description"]
    assert 'alt="一只狗"' in it["description"]
    assert "🖼 一只猫" in it["description"]


def test_missing_media_alt_renders_no_alt_attribute():
    it = make_item(dict(BASE, text="", media=["https://x/1.jpg"]), "r", 1)
    assert "alt=" not in it["description"]
    assert "🖼" not in it["description"]


def test_index_has_interaction_hooks():
    """The page must expose the guid + favourite button + app.js, and keep RSS intact."""
    from mastodon_daily.feed import render_index_html

    cfg = {"feed": {"title": "t", "link": "https://x", "description": "d"}}
    it = make_item(dict(BASE, text="hi"), "r", 1, feed_link="https://x")
    page = render_index_html(cfg, [it])

    assert f'data-guid="{BASE["id"]}"' in page
    assert f'data-id="{BASE["id"]}"' in page
    assert 'class="fav"' in page
    assert 'src="app.js?v=' in page
    assert 'id="refresh"' in page
    assert 'id="login"' in page
    assert 'src="local-refresh.js?v=' in page
