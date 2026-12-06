"""Оффлайн-тесты генератора Daily Digest: фикстуры вместо живых фидов.

Дата выпуска в тестах — 2026-12-07, «предыдущий день» — 2026-12-06 (UTC).
"""

import datetime as dt
import json
import zipfile
from pathlib import Path

import feedparser
import pytest
from ebooklib import epub

import build_site
import generate_digest as gen

FIXTURES = Path(__file__).parent / "fixtures"
ISSUE = dt.date(2026, 12, 7)
PREV = dt.date(2026, 12, 6)

URL_MAP = {
    gen.FEED_ANTHROPIC: "anthropic.xml",
    gen.FEED_OPENAI: "openai.xml",
    gen.FEED_HF: "hf.xml",
    "https://pubmed.example/rss": "pubmed.xml",
}


def load_feed(name):
    return feedparser.parse((FIXTURES / name).read_bytes())


@pytest.fixture
def fake_feeds(monkeypatch):
    def fake_fetch(url):
        name = URL_MAP.get(url)
        return load_feed(name) if name else None

    # Фиды HF/OpenAI не несут полных текстов — докачку страниц заменяем стабом.
    def fake_article(url):
        return "<p>" + "Full article text for tests. " * 30 + "</p>"

    monkeypatch.setattr(gen, "fetch_feed", fake_fetch)
    monkeypatch.setattr(gen, "fetch_full_article", fake_article)
    return fake_fetch


# --- отбор по датам -----------------------------------------------------------


def test_from_day_prev_day_only(fake_feeds):
    entries = load_feed("anthropic.xml").entries
    picked = gen.from_day(entries, PREV)
    titles = [e.title for e in picked]
    # только 6 декабря, свежие сверху; 4-е число и «раннее утро 7-го» не входят
    assert titles == ["Writing tools with agents", "Effective context engineering for AI agents"]


def test_model_releases_keywords_window_limit():
    feeds = [load_feed("openai.xml"), load_feed("hf.xml"), load_feed("anthropic.xml")]
    picked = gen.model_releases(feeds, PREV)
    titles = [e.title for e in picked]
    # окно 7 дней (30.11–06.12), ключевые слова, ≤3, свежие сверху:
    # Gradio (02.12) отрезан лимитом, Legacy (25.11) — окном.
    assert titles == [
        "Introducing our new model family",
        "SmolVLM available on the Hub",
        "Deep RL course launch",
    ]


def test_model_releases_no_dedup_within_limit(fake_feeds):
    # ключевые слова не чувствительны к регистру: title содержит "Model"
    feeds = [load_feed("openai.xml")]
    picked = gen.model_releases(feeds, PREV)
    assert any("model family" in e.title.lower() for e in picked)


def test_pubmed_newest_single():
    picked = gen.newest_entry(load_feed("pubmed.xml"))
    assert len(picked) == 1
    assert "hypertrophy" in picked[0].title


# --- очистка HTML ---------------------------------------------------------------


def test_clean_article_html_strips_media_and_unwraps_links():
    raw = (
        '<p>Text with <a href="https://x">a link</a> and '
        '<img src="https://x/p.png"/>.</p>'
        "<script>alert(1)</script>"
        "<figure><img src='y'/><figcaption>cap</figcaption></figure>"
        "<custom-tag>kept text</custom-tag>"
    )
    out = gen.clean_article_html(raw)
    assert "img" not in out and "script" not in out and "<a " not in out
    assert "a link" in out and "kept text" in out and "cap" in out
    assert "custom-tag" not in out


def test_entry_body_prefers_content_over_summary(monkeypatch):
    monkeypatch.setattr(gen, "fetch_full_article", lambda url: "<p>НЕ ДОЛЖНО ПОПАСТЬ</p>")
    entries = load_feed("anthropic.xml").entries
    body = gen.entry_body(entries[0])
    assert "Full text" in body          # длинный content:encoded из фида
    assert "Clean summary" not in body  # summary не подмешивается
    assert "НЕ ДОЛЖНО ПОПАСТЬ" not in body  # страница не докачивается


def test_entry_body_short_summary_triggers_page_fetch(monkeypatch):
    calls = []

    def fake_article(url):
        calls.append(url)
        return "<p>" + "Page body text. " * 60 + "</p>"

    monkeypatch.setattr(gen, "fetch_full_article", fake_article)
    entries = load_feed("hf.xml").entries  # HF: без description вообще
    body = gen.entry_body(entries[0])
    assert "Page body text." in body
    assert calls == [entries[0]["link"]]


def test_entry_body_page_fetch_failure_falls_back(monkeypatch):
    monkeypatch.setattr(gen, "fetch_full_article", lambda url: "")
    entries = load_feed("openai.xml").entries  # короткая аннотация
    body = gen.entry_body(entries[0])
    assert "Model announcement body." in body  # осталась аннотация из фида


# --- докачка и извлечение полных текстов ---------------------------------------


HF_PAGE = """<html><body>
<nav><a href="/">Home</a><a href="/blog">Blog</a></nav>
<div class="wrap"><div class="blog-content prose">
<p>Vision-language models for the edge are here.</p>
<p>""" + "Detailed benchmark discussion. " * 40 + """</p>
<a href="https://hf.co/models">inline link text</a>
</div></div>
<footer><p>(c) HF</p></footer>
</body></html>"""

OPENAI_PAGE = """<html><body>
<header><a href="/">OpenAI</a></header>
<article>
<p>""" + "Researchers found weaknesses in cryptography. " * 40 + """</p>
<p>Read the <a href="https://nist.gov">NIST standards</a> for details.</p>
<a aria-label="Related: Democratic governance of frontier AI" href="/x">
  <h3>Democratic governance of frontier AI</h3></a>
<a aria-label="Related: Sierra story" href="/y"><h3>Sierra completes work</h3></a>
</article>
</body></html>"""


def test_extract_article_hf_page():
    body = gen.extract_article_html(HF_PAGE)
    assert "Vision-language models for the edge" in body
    assert "Detailed benchmark discussion" in body
    assert "inline link text" in body      # текстовая ссылка развёрнута в текст
    assert "<a" not in body                # тегов ссылок не осталось
    assert "HF</p>" not in body            # футер отрезан (нет div.blog-content)
    assert len("".join(body.split())) >= gen.MIN_FULLTEXT_CHARS


def test_extract_article_openai_page_drops_related_cards():
    body = gen.extract_article_html(OPENAI_PAGE)
    assert "weaknesses in cryptography" in body
    assert "NIST standards" in body
    assert "Democratic governance of frontier AI" not in body  # карточка выброшена
    assert "Sierra completes work" not in body


def test_fetch_full_article_caches(monkeypatch):
    gen._article_cache.clear()

    class FakeResp:
        ok = True
        text = HF_PAGE
        def raise_for_status(self):
            pass

    got = []

    def fake_get(url, **kwargs):
        got.append(url)
        return FakeResp()

    monkeypatch.setattr(gen.requests, "get", fake_get)
    first = gen.fetch_full_article("https://huggingface.co/blog/smolvlm")
    second = gen.fetch_full_article("https://huggingface.co/blog/smolvlm")
    assert "Vision-language models" in first
    assert first == second          # из кэша
    assert got and len(got) == 1    # качали один раз
    gen._article_cache.clear()


# --- секции и живучесть ----------------------------------------------------------


def test_collect_sections_full(fake_feeds):
    sections, failed = gen.collect_sections(PREV, "https://pubmed.example/rss")
    assert [(s[1], len(s[3])) for s in sections] == [
        ("Anthropic Engineering", 2),
        ("OpenAI News", 2),
        ("Model Releases (last 7 days)", 3),
        ("Hugging Face Blog", 2),
        ("Strength Science (PubMed)", 1),
    ]
    assert failed == []


def test_collect_sections_survives_dead_sources(monkeypatch):
    def fake_fetch(url):
        if url == gen.FEED_HF:
            return load_feed("hf.xml")
        return None  # anthropic/openai/pubmed недоступны

    monkeypatch.setattr(gen, "fetch_feed", fake_fetch)
    sections, failed = gen.collect_sections(PREV, "https://pubmed.example/rss")
    titles = [s[1] for s in sections]
    assert "Anthropic Engineering" not in titles
    assert "OpenAI News" not in titles
    assert "Strength Science (PubMed)" not in titles
    assert "Hugging Face Blog" in titles  # живой источник продолжает работать
    assert set(failed) == {"anthropic", "openai", "pubmed"}
    # Model Releases собирается из того, что живо (только HF: SmolVLM, RL course, Gradio)
    models = next(s for s in sections if s[0] == "models")
    assert len(models[3]) == 3


# --- EPUB ------------------------------------------------------------------------


def test_build_epub_structure(tmp_path, fake_feeds):
    sections, _ = gen.collect_sections(PREV, "https://pubmed.example/rss")
    path = tmp_path / "digest-2026-12-07.epub"
    gen.build_epub(path, sections, ISSUE, PREV)
    assert path.exists() and path.stat().st_size > 1000

    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        assert names[0] == "mimetype"
        assert z.read("mimetype") == b"application/epub+zip"

        nav = z.read("EPUB/nav.xhtml").decode("utf-8")
        assert "Anthropic Engineering" in nav
        assert "Model Releases (last 7 days)" in nav
        assert "Strength Science (PubMed)" in nav
        # каждая статья — отдельный документ и подглава в оглавлении
        assert "anthropic-1.xhtml" in nav and "anthropic-2.xhtml" in nav
        assert "models-3.xhtml" in nav   # три анонса
        assert "models-4.xhtml" not in nav  # четвёртый (Gradio) отрезан лимитом
        assert "EPUB/toc.ncx" in names

        title_html = z.read("EPUB/title.xhtml").decode("utf-8")
        assert "Дайджест" in title_html and "7 декабря 2026" in title_html
        assert "6 декабря 2026" in title_html  # «материалы за предыдущий день»

        # статьи HF (пустые в фиде) наполнились докачанным текстом
        models1 = z.read("EPUB/models-1.xhtml").decode("utf-8")
        assert "Full article text for tests." in models1

        xhtml_docs = [n for n in names if n.endswith(".xhtml")]
        assert len(xhtml_docs) >= 1 + 5 + 10  # титул + 5 секций + 10 статей
        for n in xhtml_docs:
            body = z.read(n).decode("utf-8")
            assert "<img" not in body, n
            assert "<script" not in body, n

    # читается штатным ридером ebooklib, оглавление — секции + подглавы
    book = epub.read_epub(str(path))
    top_level = [item for item in book.toc if not isinstance(item, tuple)]
    nested = [item for item in book.toc if isinstance(item, tuple)]
    assert len(top_level) == 1  # титульная страница
    assert len(nested) == 5  # пять секций
    by_title = {sec[0].title: sec[1] for sec in nested}
    assert len(by_title["Anthropic Engineering"]) == 2
    assert len(by_title["Model Releases (last 7 days)"]) == 3
    assert len(by_title["Strength Science (PubMed)"]) == 1


def test_main_offline_end_to_end(tmp_path, fake_feeds, monkeypatch):
    rc = gen.main(["--out", str(tmp_path), "--date", "2026-12-07",
                   "--pubmed-url", "https://pubmed.example/rss"])
    assert rc == 0
    epub_path = tmp_path / "digest-2026-12-07.epub"
    meta_path = tmp_path / "digest-2026-12-07.meta.json"
    assert epub_path.exists() and meta_path.exists()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["date"] == "2026-12-07"
    assert meta["covers"] == "2026-12-06"
    assert meta["articles"] == 10
    assert [s["id"] for s in meta["sections"]] == [
        "anthropic", "openai", "models", "hf", "pubmed"]


def test_main_without_pubmed(tmp_path, fake_feeds, monkeypatch):
    monkeypatch.delenv(gen.PUBMED_RSS_URL_ENV, raising=False)
    rc = gen.main(["--out", str(tmp_path), "--date", "2026-12-07"])
    assert rc == 0
    meta = json.loads(
        (tmp_path / "digest-2026-12-07.meta.json").read_text(encoding="utf-8"))
    assert "pubmed" in meta["sources_failed"]
    assert "Strength Science (PubMed)" not in [s["title"] for s in meta["sections"]]


# --- сайт: ретеншн 7 дней и индексы ------------------------------------------------


def seed_site(site: Path, dates):
    for d in dates:
        (site / f"digest-{d}.epub").write_bytes(b"PK-fake")
        (site / f"digest-{d}.meta.json").write_text(json.dumps(
            {"date": d, "covers": d, "file": f"digest-{d}.epub",
             "articles": 3, "sections": []}), encoding="utf-8")


def test_build_site_prunes_and_reindexes(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    dates = [f"2026-12-{d:02d}" for d in range(1, 10)]  # 9 дней, 01–09
    seed_site(site, dates)
    (site / "digest-2026-11-20.meta.json").write_text("{}", encoding="utf-8")  # осиротевшая мета

    build_site.build_site(site, "https://owner.github.io/daily-digest", keep=7)

    left = sorted(p.name for p in site.glob("digest-*.epub"))
    assert left == [f"digest-2026-12-{d:02d}.epub" for d in range(3, 10)]
    assert not (site / "digest-2026-11-20.meta.json").exists()

    latest = json.loads((site / "latest.json").read_text(encoding="utf-8"))
    assert latest["date"] == "2026-12-09"
    assert latest["url"] == "https://owner.github.io/daily-digest/digest-2026-12-09.epub"
    assert latest["articles"] == 3

    catalog = json.loads((site / "catalog.json").read_text(encoding="utf-8"))
    assert len(catalog["items"]) == 7
    first = catalog["items"][0]
    assert first["id"] == "2026-12-09"
    assert first["title"] == "Дайджест за 9 декабря 2026"
    assert first["url"].startswith("https://owner.github.io/daily-digest/")
    assert "3 стать" in first["author"]

    index = (site / "index.html").read_text(encoding="utf-8")
    assert "digest-2026-12-09.epub" in index
    assert "digest-2026-12-02.epub" not in index


def test_build_site_requires_at_least_one_epub(tmp_path):
    with pytest.raises(SystemExit):
        build_site.build_site(tmp_path, "https://x.example", keep=7)
