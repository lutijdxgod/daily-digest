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
    # PubMed: сеть к Europe PMC тоже гасим — остаётся абстракт из фида
    monkeypatch.setattr(gen, "fetch_epmc_fulltext",
                        lambda link: ("", "бесплатный полный текст не найден (тест)"))
    return fake_fetch


# --- отбор по датам -----------------------------------------------------------


def test_plain_title_strips_markup():
    assert gen.plain_title("2,2'-Thiobis(4-methyl-6-<em>tert</em>-butylphenol)") == \
           "2,2'-Thiobis(4-methyl-6-tert-butylphenol)"
    assert gen.plain_title("Plain title") == "Plain title"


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


def test_pubmed_newest_unseen():
    picked = gen.newest_unseen(load_feed("pubmed.xml"))
    assert len(picked) == 1
    assert "hypertrophy" in picked[0].title
    # уже публиковавшаяся самая свежая — берём следующую
    picked2 = gen.newest_unseen(load_feed("pubmed.xml"),
                                exclude={"https://pubmed.ncbi.nlm.nih.gov/39990001/"})
    assert len(picked2) == 1 and "39980002" in picked2[0]["link"]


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


# --- PubMed: полный текст из Europe PMC ----------------------------------------


EPMC_XML = """<?xml version="1.0"?>
<article><body>
<title>Effects of resistance training</title>
<p>Resistance training improves hypertrophy in adults.</p>
<sec><title>Methods</title><p>We screened 4121 records.</p>
<sec><title>Subgroup analysis</title><p>Older adults gained similar results.</p></sec></sec>
</body></article>"""


class FakeResp:
    def __init__(self, payload, status=200):
        self.status_code = status
        self.text = payload
        self._json = payload if isinstance(payload, dict) else None

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._json


def test_epmc_xml_to_html():
    html = gen.epmc_xml_to_html(EPMC_XML)
    assert "<h2>Effects of resistance training</h2>" in html
    assert "<h2>Methods</h2>" in html and "<h2>Subgroup analysis</h2>" in html
    assert "screened 4121 records" in html
    assert len("".join(html.split())) >= gen.MIN_FULLTEXT_CHARS - 400


def test_pmid_from_link():
    assert gen.pmid_from_link("https://pubmed.ncbi.nlm.nih.gov/39990001/") == "39990001"
    assert gen.pmid_from_link("https://hf.co/blog/x") == ""


def test_entry_body_pubmed_with_epmc_fulltext(monkeypatch):
    def fake_epmc(link):
        return "<p>" + "Full PMC text. " * 80 + "</p>", None

    monkeypatch.setattr(gen, "fetch_epmc_fulltext", fake_epmc)
    e = next(x for x in load_feed("pubmed.xml").entries)
    e["link"] = "https://pubmed.ncbi.nlm.nih.gov/39990001/"
    e["summary"] = "Short abstract."
    body = gen.entry_body(e)
    assert "Full PMC text." in body and "Short abstract." not in body


def test_entry_body_pubmed_paywalled_keeps_abstract_with_note(monkeypatch):
    monkeypatch.setattr(gen, "fetch_epmc_fulltext",
                        lambda link: ("", "бесплатный полный текст не найден — только абстракт"))
    e = load_feed("pubmed.xml").entries[0]
    e["link"] = "https://pubmed.ncbi.nlm.nih.gov/39980002/"
    body = gen.entry_body(e)
    assert "Newest - must be picked." in body
    assert "только абстракт" in body


def test_fetch_epmc_fulltext_flow(monkeypatch):
    calls = []
    long_xml = EPMC_XML.replace(
        "</body>", "<p>Additional methods detail and results discussion. </p>" * 60 + "</body>")

    def fake_get(url, **kw):
        calls.append(url)
        if "search" in url:
            return FakeResp({"resultList": {"result": [
                {"inEPMC": "Y", "pmcid": "PMC1234567"}]}})
        return FakeResp(long_xml)

    monkeypatch.setattr(gen.requests, "get", fake_get)
    html, note = gen.fetch_epmc_fulltext("https://pubmed.ncbi.nlm.nih.gov/39990001/")
    assert note is None and "screened 4121 records" in html
    assert any("PMC1234567/fullTextXML" in u for u in calls)

    # без бесплатной копии — заметка, без падения
    def fake_get_closed(url, **kw):
        if "search" in url:
            return FakeResp({"resultList": {"result": [
                {"inEPMC": "N", "pmcid": None}]}})
        return FakeResp("", 404)

    monkeypatch.setattr(gen.requests, "get", fake_get_closed)
    html, note = gen.fetch_epmc_fulltext("https://pubmed.ncbi.nlm.nih.gov/39990001/")
    assert html == "" and "только абстракт" in note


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


# --- дедупликация: никаких повторов между выпусками и внутри выпуска ------------


def test_models_exclude_already_published(fake_feeds):
    # «Ash»-подобная ситуация: два самых свежих анонса уже выходили —
    # выпуск берёт следующие по свежести, а не повторяет их.
    seen = {
        "https://openai.com/news/new-model-family",
        "https://huggingface.co/blog/smolvlm",
    }
    sections, _ = gen.collect_sections(PREV, None, seen=seen)
    models = next(s for s in sections if s[0] == "models")
    titles = [e.title for e in models[3]]
    assert titles == ["Deep RL course launch", "Gradio 3 released"]


def test_pubmed_picks_newest_unseen(fake_feeds):
    seen = {"https://pubmed.ncbi.nlm.nih.gov/39990001/"}
    sections, _ = gen.collect_sections(PREV, "https://pubmed.example/rss", seen=seen)
    pubmed = next(s for s in sections if s[0] == "pubmed")
    assert len(pubmed[3]) == 1
    assert "39980002" in pubmed[3][0]["link"]  # следующая по свежести


def test_daily_sections_ignore_seen(fake_feeds):
    # Перевыпуск за ту же дату: дневные статьи уже выходили (в seen), но
    # дневные секции обязаны их сохранить — seen фильтрует только анонсы/PubMed.
    feed = load_feed("openai.xml")
    seen = {e["link"] for e in feed.entries}  # все openai-ссылки «уже публиковались»
    sections, _ = gen.collect_sections(PREV, None, seen=seen)
    openai_sec = next(s for s in sections if s[0] == "openai")
    assert len(openai_sec[3]) == 2  # обе статьи за предыдущий день на месте

def test_pubmed_all_seen_skips_section(fake_feeds):
    feed = load_feed("pubmed.xml")
    seen = {e["link"] for e in feed.entries}
    sections, _ = gen.collect_sections(PREV, "https://pubmed.example/rss", seen=seen)
    assert "pubmed" not in [s[0] for s in sections]


def test_no_intra_digest_duplicates(fake_feeds):
    # «Introducing our new model family» — за предыдущий день И с ключевым словом:
    # должна попасть ТОЛЬКО в OpenAI News, анонсы её не дублируют.
    sections, _ = gen.collect_sections(PREV, "https://pubmed.example/rss")
    all_titles = [e.get("title") for *_, entries in sections for e in entries]
    assert all_titles.count("Introducing our new model family") == 1
    openai_sec = next(s for s in sections if s[0] == "openai")
    models_sec = next(s for s in sections if s[0] == "models")
    assert "Introducing our new model family" in [e.title for e in openai_sec[3]]
    assert "Introducing our new model family" not in [e.title for e in models_sec[3]]


def test_meta_contains_links(tmp_path, fake_feeds, monkeypatch):
    monkeypatch.delenv(gen.PUBMED_RSS_URL_ENV, raising=False)
    gen.main(["--out", str(tmp_path), "--date", "2026-12-07"])
    meta = json.loads(
        (tmp_path / "digest-2026-12-07.meta.json").read_text(encoding="utf-8"))
    assert len(meta["links"]) == meta["articles"]
    assert "https://openai.com/news/new-model-family" in meta["links"]


def test_load_seen_links_from_site_dir(tmp_path):
    for d, links in (("2026-12-06", ["https://a/1"]),
                     ("2026-12-07", ["https://a/2"]),
                     ("2026-12-08", None)):  # старый формат меты — без links
        meta = {"date": d}
        if links:
            meta["links"] = links
        (tmp_path / f"digest-{d}.meta.json").write_text(
            json.dumps(meta), encoding="utf-8")
    assert gen.load_seen_links(tmp_path) == {"https://a/1", "https://a/2"}
    assert gen.load_seen_links(None) == set()


def test_collect_sections_full(fake_feeds):
    sections, failed = gen.collect_sections(PREV, "https://pubmed.example/rss")
    assert [(s[1], len(s[3])) for s in sections] == [
        ("Anthropic Engineering", 2),
        ("OpenAI News", 2),
        ("Model Releases (last 7 days)", 2),  # SmolVLM и OpenAI-анонс ушли в дневные секции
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
    # Model Releases собирается из того, что живо. SmolVLM уходит в дневную
    # секцию HF (за 06.12), анонсам остаются RL course и Gradio.
    models = next(s for s in sections if s[0] == "models")
    assert [e.title for e in models[3]] == ["Deep RL course launch", "Gradio 3 released"]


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
        assert "models-2.xhtml" in nav   # два анонса
        assert "models-3.xhtml" not in nav  # остальное ушло дневным секциям
        assert "EPUB/toc.ncx" in names

        title_html = z.read("EPUB/title.xhtml").decode("utf-8")
        assert "Дайджест" in title_html and "7 декабря 2026" in title_html
        assert "6 декабря 2026" in title_html  # «материалы за предыдущий день»

        # статьи HF (пустые в фиде) наполнились докачанным текстом
        models1 = z.read("EPUB/models-1.xhtml").decode("utf-8")
        assert "Full article text for tests." in models1

        xhtml_docs = [n for n in names if n.endswith(".xhtml")]
        assert len(xhtml_docs) >= 1 + 5 + 9   # титул + 5 секций + 9 статей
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
    assert len(by_title["Model Releases (last 7 days)"]) == 2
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
    assert meta["articles"] == 9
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
