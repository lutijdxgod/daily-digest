#!/usr/bin/env python3
"""Daily Digest — сборка ежедневного EPUB-дайджеста из RSS-фидов.

Логика (вся «дата» считается здесь, в GitHub Action, а не на читалке):
  * выпуск датирован днём запуска (issue date);
  * «предыдущий день» = issue date - 1 день (00:00–23:59 UTC);
  * секции:
      1. Anthropic Engineering — все записи за предыдущий день;
      2. OpenAI News           — все записи за предыдущий день;
      3. Model Releases        — до 3 самых свежих записей за 7 дней,
         в заголовке/описании которых есть ключевые слова (model, release,
         announce, launch, preview, available), источники: OpenAI + HF Blog
         (+ Anthropic-фид);
      4. Hugging Face Blog     — все записи за предыдущий день;
      5. Strength Science      — самая свежая запись из PubMed-RSS (лимит 1).
  * пустой источник => секция просто пропускается, сборка не ломается.

Выход: out/digest-YYYY-MM-DD.epub + out/digest-YYYY-MM-DD.meta.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import html as html_mod
import json
import os
import re
import sys
from pathlib import Path

import feedparser
import requests
from bs4 import BeautifulSoup, Comment
from ebooklib import epub

# --- Конфигурация источников ------------------------------------------------

FEED_ANTHROPIC = "https://raw.githubusercontent.com/Olshansk/rss-feeds/main/feeds/feed_anthropic_engineering.xml"
FEED_OPENAI = "https://openai.com/news/rss.xml"
FEED_HF = "https://huggingface.co/blog/feed.xml"

# URL PubMed-RSS создаётся ОДИН раз вручную на pubmed.ncbi.nlm.nih.gov
# («Create RSS» для поискового запроса, см. README репозитория) и содержит
# rss_guid. Прописывается переменной окружения PUBMED_RSS_URL в workflow
# (Settings → Secrets and variables → Actions → Variables).
PUBMED_RSS_URL_ENV = "PUBMED_RSS_URL"

PUBMED_QUERY = (
    '("resistance training"[MeSH Terms] OR "strength training"[tiab] '
    'OR "hypertrophy"[tiab]) AND (review[pt] OR systematic review[pt] '
    "OR randomized controlled trial[pt])"
)

MODEL_KEYWORDS = ("model", "release", "announce", "launch", "preview", "available")
MODEL_RELEASES_LIMIT = 3
MODEL_RELEASES_WINDOW_DAYS = 7

# Многие фиды (HF Blog вообще без description, OpenAI — с короткой аннотацией)
# не несут полного текста. Если из фида вышло меньше MIN_FULLTEXT_CHARS
# символов — Action докачивает страницу статьи и извлекает контент.
MIN_FULLTEXT_CHARS = 400
MAX_ARTICLE_FETCHES = 30  # страховка от «сумасшедшего» дня
PAGE_TIMEOUT = 30

# PubMed: полные тексты у издателей платны, но большинство обзоров/RCT
# выкладывают бесплатную копию в Europe PMC. Если она есть — берём оттуда,
# нет — остаётся абстракт из фида (с пометкой в карточке статьи).
EPMC_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
EPMC_FULLTEXT = "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC/{pmcid}/fullTextXML"
EPMC_TEXT_CAP = 120_000  # символов HTML: защитить выпуск от 100-страничных мегаобзоров

HTTP_TIMEOUT = 30
UA = "daily-digest/1.0 (CrossPoint X4 Pro plugin; +https://github.com/)"

MONTHS_RU = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля", 5: "мая", 6: "июня",
    7: "июля", 8: "августа", 9: "сентября", 10: "октября", 11: "ноября", 12: "декабря",
}

SECTION_ANTHROPIC = ("anthropic", "Anthropic Engineering", "Anthropic Engineering")
SECTION_OPENAI = ("openai", "OpenAI News", "OpenAI News")
SECTION_MODELS = ("models", "Model Releases (last 7 days)", "Model Releases")
SECTION_HF = ("hf", "Hugging Face Blog", "Hugging Face Blog")
SECTION_PUBMED = ("pubmed", "Strength Science (PubMed)", "Strength Science (PubMed)")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def esc(text: str) -> str:
    return html_mod.escape(text or "", quote=False)


def plain_title(text: str) -> str:
    """Заголовки фидов бывают с разметкой (<em>…</em>) — в e-ink заголовке
    ей не место; оставляем чистый текст."""
    return re.sub(r"<[^>]+>", "", text or "").strip()


def ru_date(d: dt.date) -> str:
    return f"{d.day} {MONTHS_RU[d.month]} {d.year}"


def ru_articles(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} статья"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return f"{n} статьи"
    return f"{n} статей"


# --- Даты --------------------------------------------------------------------


def dates_for(issue_override: str | None) -> tuple[dt.date, dt.date]:
    """(issue_date, prev_day). Вся арифметика — только здесь, на стороне Action."""
    if issue_override:
        issue = dt.date.fromisoformat(issue_override)
    else:
        issue = dt.datetime.now(dt.timezone.utc).date()
    return issue, issue - dt.timedelta(days=1)


# --- Фиды --------------------------------------------------------------------


def fetch_feed(url: str) -> feedparser.FeedParserDict | None:
    """Скачать и распарсить фид. None => источник недоступен, секция пропускается."""
    try:
        resp = requests.get(url, timeout=HTTP_TIMEOUT, headers={"User-Agent": UA})
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
        if parsed.get("bozo") and not parsed.entries:
            log(f"WARN: фид повреждён: {url}")
            return None
        return parsed
    except Exception as exc:  # сеть/таймаут/DNS — не повод ломать сборку
        log(f"WARN: фид недоступен ({exc.__class__.__name__}: {exc}): {url}")
        return None


def entry_dt(entry) -> dt.datetime | None:
    """Дата записи (UTC). published, иначе updated."""
    for key in ("published_parsed", "updated_parsed"):
        st = entry.get(key)
        if st:
            return dt.datetime(*st[:6], tzinfo=dt.timezone.utc)
    return None


def entry_key(entry) -> str:
    """Ключ дедупликации: ссылка, иначе заголовок."""
    return entry.get("link") or entry.get("title", "")


def from_day(entries, day: dt.date) -> list:
    """Записи, чья дата попадает в календарный день (UTC)."""
    out = []
    for e in entries:
        d = entry_dt(e)
        if d is not None and d.date() == day:
            out.append(e)
    out.sort(key=entry_dt, reverse=True)  # свежие сверху
    return out


def model_releases(feeds: list, end_day: dt.date, exclude: set | None = None) -> list:
    """До MODEL_RELEASES_LIMIT самых свежих записей за окно в 7 дней,
    где в title или summary есть одно из ключевых слов (без учёта регистра).
    `exclude` — ссылки/ключи, уже публиковавшиеся в прошлых выпусках или
    забранные дневными секциями: анонсы не должны повторяться день за днём."""
    window_start = end_day - dt.timedelta(days=MODEL_RELEASES_WINDOW_DAYS - 1)
    exclude = set(exclude or ())
    seen_keys: set[str] = set()
    candidates = []
    for feed in feeds:
        if not feed:
            continue
        for e in feed.entries:
            key = entry_key(e)
            if key in exclude or key in seen_keys:
                continue
            d = entry_dt(e)
            if d is None or not (window_start <= d.date() <= end_day):
                continue
            haystack = f"{e.get('title', '')} {e.get('summary', '')}".lower()
            if not any(k in haystack for k in MODEL_KEYWORDS):
                continue
            seen_keys.add(key)
            candidates.append(e)
    candidates.sort(key=entry_dt, reverse=True)
    return candidates[:MODEL_RELEASES_LIMIT]


def newest_unseen(feed, exclude: set | None = None) -> list:
    """Самая свежая запись фида, ещё не публиковавшаяся (лимит 1) — для PubMed:
    если фид молчит, выпуск не должен повторять одну и ту же статью."""
    if not feed or not feed.entries:
        return []
    exclude = set(exclude or ())
    with_dt = sorted(
        (e for e in feed.entries if entry_dt(e) is not None),
        key=entry_dt, reverse=True)
    for e in with_dt:
        if entry_key(e) not in exclude:
            return [e]
    return []


# --- Очистка HTML (только текст, без картинок/мультимедиа) --------------------


STRIP_ENTIRELY = {
    "script", "style", "img", "picture", "svg", "video", "audio", "iframe",
    "object", "embed", "form", "input", "button", "select", "textarea",
    "canvas", "map", "noscript",
}
KEEP_TAGS = {
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "blockquote", "pre", "code",
    "em", "strong", "i", "b", "u", "sub", "sup",
    "table", "thead", "tbody", "tr", "td", "th",
    "dl", "dt", "dd", "span",
}


def clean_article_html(raw: str) -> str:
    """Оставить читаемый текст: картинки/скрипты выкинуть, ссылки развернуть в текст."""
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "html.parser")
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for tag in soup.find_all(list(STRIP_ENTIRELY)):
        tag.decompose()
    for tag in soup.find_all(True):  # от внешних к внутренним не важно: unwrap безопасен
        if tag.name == "a":
            tag.unwrap()
        elif tag.name not in KEEP_TAGS:
            tag.unwrap()
    text = str(soup)
    return text.strip()


def entry_body(entry) -> str:
    """Полный текст записи. PubMed-ссылкам — бесплатный полный текст из
    Europe PMC (иначе абстракт из фида). Остальным: content/summary из фида;
    если текста меньше MIN_FULLTEXT_CHARS — докачать страницу статьи.
    Неудачи не ломают сборку: остаётся аннотация из фида."""
    content = entry.get("content")
    if content and getattr(content[0], "value", ""):
        raw = content[0].value
    else:
        raw = entry.get("summary", "")
    body = clean_article_html(raw)
    link = entry.get("link", "")

    if "pubmed.ncbi.nlm.nih.gov/" in link:
        full, note = fetch_epmc_fulltext(link)
        if full:
            return full
        if note:
            return body + f'<p class="meta">({esc(note)})</p>'
        return body

    plain = "".join(body.split())
    if len(plain) >= MIN_FULLTEXT_CHARS or not link:
        return body

    full = fetch_full_article(link)
    return full if full else body


# --- PubMed: бесплатный полный текст через Europe PMC ---------------------------


def pmid_from_link(link: str) -> str:
    m = re.search(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d+)", link or "")
    return m.group(1) if m else ""


def epmc_xml_to_html(xml_text: str) -> str:
    """JATS XML (fullTextXML Europe PMC) → простой HTML: заголовки секций и
    абзацы. Таблицы/сноски выпадают обычным текстом — для e-ink это норма."""
    soup = BeautifulSoup(xml_text, "xml")
    body = soup.find("body")
    if body is None:
        return ""
    parts = []
    for el in body.find_all(["title", "p"]):
        if el.name == "title":
            text = el.get_text(" ", strip=True)
            if text:
                parts.append(f"<h2>{esc(text)}</h2>")
        else:
            text = el.get_text(" ", strip=True)
            if text:
                parts.append(f"<p>{esc(text)}</p>")
    html = "".join(parts)
    if len(html) > EPMC_TEXT_CAP:
        html = html[:EPMC_TEXT_CAP] + "<p>(текст сокращён — продолжение по ссылке на источник)</p>"
    return html


def fetch_epmc_fulltext(pubmed_link: str) -> tuple[str, str | None]:
    """(html, note). Ищет бесплатную копию статьи в Europe PMC: сначала
    метаданные (PMCID, inEPMC), затем сам fullTextXML."""
    pmid = pmid_from_link(pubmed_link)
    if not pmid:
        return "", None
    try:
        resp = requests.get(
            EPMC_SEARCH,
            params={"query": f"EXT_ID:{pmid}", "resultType": "core", "format": "json"},
            timeout=PAGE_TIMEOUT, headers={"User-Agent": UA})
        resp.raise_for_status()
        results = resp.json().get("resultList", {}).get("result", [])
        if not results:
            return "", None
        rec = results[0]
        if rec.get("inEPMC") != "Y" or not rec.get("pmcid"):
            return "", "бесплатный полный текст не найден — только абстракт"
        resp = requests.get(
            EPMC_FULLTEXT.format(pmcid=rec["pmcid"]),
            timeout=PAGE_TIMEOUT, headers={"User-Agent": UA})
        resp.raise_for_status()
        html = epmc_xml_to_html(resp.text)
        if len("".join(html.split())) < MIN_FULLTEXT_CHARS:
            return "", "бесплатный полный текст не извлёкся — только абстракт"
        return html, None
    except Exception as exc:
        log(f"WARN: Europe PMC недоступен ({exc.__class__.__name__}): {pubmed_link}")
        return "", None


# --- Докачка полных текстов со страниц статей -----------------------------------

_article_cache: dict[str, str] = {}
_fetch_count = 0

PAGE_STRIP = {
    "script", "style", "noscript", "svg", "iframe", "form", "nav", "aside",
    "footer", "header", "button", "img", "picture", "video", "audio",
}


def extract_article_html(page_html: str) -> str:
    """Извлечь текст статьи из HTML страницы (без ИИ, только DOM-правила):
    div.blog-content (Hugging Face) → <article> → <main> → div.prose;
    карточки-ссылки «похожих статей» (блочные <a> с заголовком/картинкой)
    выкидываются, обычные ссылки разворачиваются в текст."""
    soup = BeautifulSoup(page_html, "html.parser")
    node = None
    for selector in ("div.blog-content", "article", "main", "[class*=prose]"):
        try:
            node = soup.select_one(selector)
        except Exception:
            node = None
        if node is not None:
            break
    if node is None:
        node = soup.body or soup

    for tag in node.find_all(list(PAGE_STRIP)):
        tag.decompose()
    for tag in node.find_all(string=lambda s: isinstance(s, Comment)):
        tag.extract()
    # Блочные карточки-ссылки (похожие статьи, меню) — мусор; текстовые
    # ссылки внутри абзацев оставляем (разворачиваем в текст).
    for a in node.find_all("a"):
        if a.has_attr("aria-label") or a.find(["h1", "h2", "h3", "h4", "img", "svg"]) is not None:
            a.decompose()
        else:
            a.unwrap()
    for tag in node.find_all(True):
        if tag.name not in KEEP_TAGS:
            tag.unwrap()
    return str(node).strip()


def fetch_full_article(url: str) -> str:
    """Скачать страницу статьи и вернуть очищенный HTML (или '' при неудаче).
    Результаты кэшируются: одна статья в двух секциях не качается дважды."""
    global _fetch_count
    if url in _article_cache:
        return _article_cache[url]
    if _fetch_count >= MAX_ARTICLE_FETCHES:
        log(f"WARN: лимит докачек статей достигнут, пропускаю {url}")
        return ""
    _fetch_count += 1
    try:
        resp = requests.get(url, timeout=PAGE_TIMEOUT, headers={"User-Agent": UA})
        resp.raise_for_status()
        cleaned = extract_article_html(resp.text)
    except Exception as exc:
        log(f"WARN: не удалось докачать статью ({exc.__class__.__name__}): {url}")
        cleaned = ""
    if len("".join(cleaned.split())) < MIN_FULLTEXT_CHARS:
        log(f"WARN: со страницы статьи извлечено слишком мало текста: {url}")
        cleaned = ""
    _article_cache[url] = cleaned
    return cleaned


# --- EPUB ---------------------------------------------------------------------

CSS = """body { margin: 0; padding: 0.2em 0.4em; }
h1 { font-size: 1.5em; line-height: 1.25; margin: 0.5em 0 0.4em; }
h2 { font-size: 1.3em; line-height: 1.25; margin: 0.6em 0 0.3em; }
h3, h4, h5, h6 { font-size: 1.1em; margin: 0.7em 0 0.3em; }
p, ul, ol, blockquote, dl { margin: 0.5em 0; }
li { margin: 0.25em 0 0.25em 1em; }
blockquote { margin: 0.5em 1em; }
a { text-decoration: none; }
.meta { font-size: 0.9em; margin: 0.2em 0 0.8em; }
.src { word-break: break-all; }
pre { white-space: pre-wrap; margin: 0.5em 0; }
code, pre { font-size: 0.9em; }
table { border-collapse: collapse; margin: 0.5em 0; }
td, th { border: 1px solid; padding: 0.2em 0.4em; }
hr { border: none; border-top: 1px solid; margin: 0.8em 0; }
"""


def _chapter(file_name: str, title: str, body: str, lang: str = "en") -> epub.EpubHtml:
    item = epub.EpubHtml(title=title, file_name=file_name, lang=lang)
    item.content = f"<h1>{esc(title)}</h1>\n{body}"
    return item


def build_epub(path: Path, sections: list, issue: dt.date, prev_day: dt.date) -> None:
    """Собрать EPUB: титульная страница + главы-секции, каждая статья — подглава."""
    book = epub.EpubBook()
    book.set_identifier(f"daily-digest-{issue.isoformat()}")
    book.set_title(f"Daily Digest — {issue.isoformat()}")
    book.set_language("en")
    book.add_author("Daily Digest")

    css_item = epub.EpubItem(uid="css", file_name="style/main.css",
                             media_type="text/css", content=CSS)
    book.add_item(css_item)

    # Титульная страница: «Дайджест за 7 декабря 2026»
    if sections:
        toc_links = "".join(
            f'<li><a href="{sid}.xhtml">{esc(title)}</a> — {ru_articles(len(entries))}</li>'
            for sid, title, _, entries in sections
        )
        title_body = (
            f"<h1>Дайджест<br/>за {ru_date(issue)}</h1>"
            f'<p class="meta">Свежее за {ru_date(prev_day)} (UTC) · '
            f"анонсы моделей за последние {MODEL_RELEASES_WINDOW_DAYS} дней</p>"
            f"<hr/><h2>Разделы</h2><ul>{toc_links}</ul>"
        )
    else:
        title_body = (
            f"<h1>Дайджест<br/>за {ru_date(issue)}</h1>"
            f'<p class="meta">Свежее за {ru_date(prev_day)} (UTC)</p><hr/>'
            f"<p>По выбранным источникам за сутки ничего не нашлось. "
            f"Следующий выпуск — завтра.</p>"
        )
    title_page = _chapter("title.xhtml", f"Дайджест за {ru_date(issue)}", title_body, lang="ru")
    title_page.add_item(css_item)
    book.add_item(title_page)

    toc = [title_page]
    spine = [title_page]
    for sid, sec_title, source_label, entries in sections:
        # Страница секции с мини-списком статей
        mini = "".join(
            f'<li><a href="{sid}-{i}.xhtml">{esc(plain_title(e.get("title", "Без заголовка")))}</a></li>'
            for i, e in enumerate(entries, start=1)
        )
        landing = _chapter(f"{sid}.xhtml", sec_title, f"<ul>{mini}</ul><hr/>")
        landing.add_item(css_item)
        book.add_item(landing)
        spine.append(landing)

        articles = []
        for i, e in enumerate(entries, start=1):
            d = entry_dt(e)
            when = ru_date(d.date()) if d else ""
            link = e.get("link", "")
            meta_bits = [esc(source_label)]
            if when:
                meta_bits.append(esc(when))
            if link:
                meta_bits.append(f'<span class="src">{esc(link)}</span>')
            body = (
                f'<p class="meta">{" · ".join(meta_bits)}</p><hr/>' + entry_body(e)
            )
            art = _chapter(f"{sid}-{i}.xhtml", plain_title(e.get("title", "Без заголовка")), body)
            art.add_item(css_item)
            book.add_item(art)
            spine.append(art)
            articles.append(art)

        # Секция — глава верхнего уровня, статьи — подглавы
        toc.append((epub.Section(sec_title, href=landing.file_name), articles))

    book.toc = tuple(toc)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = spine

    epub.write_epub(str(path), book, {})


# --- Сборка -------------------------------------------------------------------


def load_seen_links(site_dir: Path | None) -> set:
    """Ссылки статей из мет ВСЕХ выпусков на сайте (включая перегенерируемый:
    его старая версия уже дошла до читателя). Пусто для старых мет без links."""
    seen: set = set()
    if not site_dir:
        return seen
    for p in sorted(site_dir.glob("digest-*.meta.json")):
        try:
            meta = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        seen.update(meta.get("links") or [])
    if seen:
        log(f"Дедупликация: {len(seen)} ссылок из прошлых выпусков")
    return seen


def collect_sections(prev_day: dt.date, pubmed_url: str | None,
                     seen: set | None = None) -> tuple[list, list]:
    """Собрать секции по правилам. Возвращает (sections, failed_sources).

    От повторов защищают два механизма:
      * seen — ссылки статей прошлых выпусков; учитывают только «скользящие»
        секции (анонсы за 7 дней и PubMed). Дневные секции привязаны к дате
        и по построению не могут повторить статью другого дня, поэтому seen
        их не фильтрует — иначе перевыпуск за дату терял бы свои статьи.
      * порядок претензий: дневные секции разбирают «свои» статьи первыми,
        Model Releases берёт только остаток — статья не попадает в выпуск
        дважды (в дневную секцию и в анонсы).
    Порядок секций в EPUB — по спецификации, независимо от порядка разбора."""
    failed = []
    feeds = {name: fetch_feed(url) for name, url in (
        ("anthropic", FEED_ANTHROPIC), ("openai", FEED_OPENAI), ("hf", FEED_HF),
    )}
    for name, feed in feeds.items():
        if feed is None:
            failed.append(name)

    seen = set(seen or ())
    used: set = set()  # занято секциями ЭТОГО выпуска

    def claim_daily(entries):
        """Дневная секция: не отдаёт статьи анонсам, но игнорирует seen."""
        kept = [e for e in entries if entry_key(e) not in used]
        used.update(entry_key(e) for e in kept)
        return kept

    sections = []
    # 1–2: дневные секции Anthropic и OpenAI
    for section, feed in ((SECTION_ANTHROPIC, feeds["anthropic"]),
                          (SECTION_OPENAI, feeds["openai"])):
        kept = claim_daily(from_day(feed.entries if feed else [], prev_day))
        if kept:
            sections.append((*section, kept))

    # HF-дневные статьи разбираем ДО анонсов (анонс не должен отбирать их у
    # родной секции), но в EPUB секция HF идёт после Model Releases.
    hf_kept = claim_daily(from_day(feeds["hf"].entries if feeds["hf"] else [], prev_day))

    # 3: анонсы моделей — только то, что ещё не публиковалось
    models_kept = model_releases(
        [feeds["openai"], feeds["hf"], feeds["anthropic"]], prev_day,
        exclude=used | seen)
    used.update(entry_key(e) for e in models_kept)
    if models_kept:
        sections.append((*SECTION_MODELS, models_kept))

    # 4: Hugging Face Blog (день)
    if hf_kept:
        sections.append((*SECTION_HF, hf_kept))

    # 5: PubMed — самая свежая ещё не публиковавшаяся
    if pubmed_url:
        pubmed = fetch_feed(pubmed_url)
        if pubmed is None:
            failed.append("pubmed")
        else:
            kept = newest_unseen(pubmed, exclude=used | seen)
            used.update(entry_key(e) for e in kept)
            if kept:
                sections.append((*SECTION_PUBMED, kept))
    else:
        log("WARN: PubMed RSS не настроен (PUBMED_RSS_URL пуст) — секция пропущена")
        failed.append("pubmed")
    return sections, failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Собрать EPUB-дайджест")
    parser.add_argument("--out", default="out", help="каталог для результатов")
    parser.add_argument("--date", default=None, help="дата выпуска YYYY-MM-DD (по умолчанию сегодня UTC)")
    parser.add_argument("--site-dir", default=None,
                        help="каталог сайта (ветка gh-pages): оттуда читаются меты прошлых "
                             "выпусков, чтобы не публиковать одни и те же статьи повторно")
    parser.add_argument("--pubmed-url", default=None,
                        help="URL PubMed-RSS (по умолчанию из переменной окружения PUBMED_RSS_URL)")
    args = parser.parse_args(argv)

    issue, prev_day = dates_for(args.date)
    pubmed_url = args.pubmed_url or os.environ.get(PUBMED_RSS_URL_ENV, "").strip() or None
    seen = load_seen_links(Path(args.site_dir) if args.site_dir else None)

    log(f"Выпуск: {issue} (материалы за {prev_day}, UTC)")
    sections, failed = collect_sections(prev_day, pubmed_url, seen=seen)
    total = sum(len(entries) for *_, entries in sections)
    for sid, title, _, entries in sections:
        log(f"  секция {title}: {len(entries)} статей")
    for name in failed:
        log(f"  источник недоступен/пуст: {name}")
    log(f"Итого статей: {total}")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    epub_name = f"digest-{issue.isoformat()}.epub"
    epub_path = out_dir / epub_name
    build_epub(epub_path, sections, issue, prev_day)
    log(f"EPUB: {epub_path} ({epub_path.stat().st_size} байт)")

    meta = {
        "date": issue.isoformat(),
        "covers": prev_day.isoformat(),
        "file": epub_name,
        "size": epub_path.stat().st_size,
        "articles": total,
        "sections": [
            {"id": sid, "title": title, "count": len(entries)}
            for sid, title, _, entries in sections
        ],
        "links": [entry_key(e) for *_, entries in sections for e in entries],
        "sources_failed": failed,
    }
    meta_path = out_dir / f"digest-{issue.isoformat()}.meta.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"Мета: {meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
