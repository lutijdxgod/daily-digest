#!/usr/bin/env python3
"""Обслуживание сайта GitHub Pages для Daily Digest.

Выполняется в Action ПОСЛЕ добавления свежего EPUB в каталог сайта:
  * удаляет выпуски старше --keep дней (по дате в имени файла);
  * регенерирует latest.json   — метаданные последнего выпуска (для plugin.js);
  * регенерирует catalog.json  — список выпусков в формате device.json-каталога
                                  (для скачивания прямо с читалки);
  * регенерирует index.html    — простая страница для человека.

Использование: python generator/build_site.py <site_dir> --base-url https://OWNER.github.io/REPO
"""

from __future__ import annotations

import argparse
import datetime as dt
import html as html_mod
import json
import re
import sys
from pathlib import Path

EPUB_RE = re.compile(r"^digest-(\d{4}-\d{2}-\d{2})\.epub$")
DEFAULT_KEEP = 7

MONTHS_RU = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля", 5: "мая", 6: "июня",
    7: "июля", 8: "августа", 9: "сентября", 10: "октября", 11: "ноября", 12: "декабря",
}


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def esc(text: str) -> str:
    return html_mod.escape(text or "", quote=True)


def ru_date(d: dt.date) -> str:
    return f"{d.day} {MONTHS_RU[d.month]} {d.year}"


def ru_articles(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} статья"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return f"{n} статьи"
    return f"{n} статей"


def load_meta(site: Path, date: str) -> dict:
    meta_path = site / f"digest-{date}.meta.json"
    if meta_path.exists():
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def prune(site: Path, keep: int) -> list[str]:
    """Оставить `keep` самых свежих digest-*.epub, удалить остальные и их .meta.json."""
    dated = []
    for f in site.glob("digest-*.epub"):
        m = EPUB_RE.match(f.name)
        if m:
            dated.append((m.group(1), f))
    dated.sort(key=lambda t: t[0], reverse=True)  # ISO-даты сортируются как строки

    removed = []
    for date, f in dated[keep:]:
        f.unlink(missing_ok=True)
        (site / f"digest-{date}.meta.json").unlink(missing_ok=True)
        removed.append(f.name)
    for f in site.glob("digest-*.meta.json"):  # осиротевшие мета без EPUB
        m = re.match(r"^digest-(\d{4}-\d{2}-\d{2})\.meta\.json$", f.name)
        if m and not (site / f"digest-{m.group(1)}.epub").exists():
            f.unlink(missing_ok=True)
            removed.append(f.name)
    return removed


def build_site(site: Path, base_url: str, keep: int) -> None:
    epubs = sorted(
        (m.group(1), f) for f in site.glob("digest-*.epub") if (m := EPUB_RE.match(f.name))
    )
    if not epubs:
        raise SystemExit("нет ни одного digest-YYYY-MM-DD.epub — сайт не собирается")
    epubs.reverse()  # свежие первыми

    removed = prune(site, keep)
    for name in removed:
        log(f"удалён старый выпуск: {name}")

    base = base_url.rstrip("/")

    # latest.json — метаданные самого свежего выпуска
    latest_date, latest_file = epubs[0]
    meta = load_meta(site, latest_date)
    latest = {
        "date": latest_date,
        "covers": meta.get("covers"),
        "file": latest_file.name,
        "url": f"{base}/{latest_file.name}",
        "size": latest_file.stat().st_size,
        "articles": meta.get("articles"),
        "sections": meta.get("sections", []),
        "built_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
    }
    (site / "latest.json").write_text(
        json.dumps(latest, ensure_ascii=False, indent=1), encoding="utf-8")

    # catalog.json — формат device.json-каталога (только title обязателен)
    items = []
    for date, f in epubs[:keep]:
        m = load_meta(site, date)
        articles = m.get("articles")
        author = ru_articles(articles) if articles is not None else "EPUB-дайджест"
        items.append({
            "title": f"Дайджест за {ru_date(dt.date.fromisoformat(date))}",
            "author": author,
            "id": date,
            "url": f"{base}/{f.name}",
        })
    (site / "catalog.json").write_text(
        json.dumps({"items": items}, ensure_ascii=False, indent=1), encoding="utf-8")

    # index.html — простая страница для человека
    rows = "".join(
        f'<li><a href="{esc(f.name)}">{esc(ru_date(dt.date.fromisoformat(date)))}</a>'
        f" ({f.stat().st_size // 1024} КБ)</li>"
        for date, f in epubs[:keep]
    )
    page = (
        "<!DOCTYPE html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>Daily Digest</title>"
        "<style>body{font-family:sans-serif;max-width:34em;margin:1em auto;"
        "padding:0 .5em}li{margin:.4em 0}</style></head><body>"
        "<h1>Daily Digest</h1>"
        "<p>Ежедневный EPUB-дайджест: Anthropic Engineering, OpenAI News, "
        "анонсы моделей, Hugging Face Blog, strength science (PubMed).</p>"
        f"<p>Свежий выпуск: <a href=\"{esc(latest_file.name)}\">"
        f"{esc(ru_date(dt.date.fromisoformat(latest_date)))}</a></p>"
        f"<h2>Выпуски</h2><ol>{rows}</ol>"
        "<p>Хранятся последние 7 дней.</p></body></html>\n"
    )
    (site / "index.html").write_text(page, encoding="utf-8")
    log(f"сайт: {len(epubs[:keep])} выпусков, свежий {latest_file.name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Обновить сайт Daily Digest")
    parser.add_argument("site_dir", help="каталог сайта (ветка gh-pages)")
    parser.add_argument("--base-url", required=True,
                        help="публичный базовый URL сайта, например https://OWNER.github.io/REPO")
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP,
                        help="сколько выпусков хранить (по умолчанию 7)")
    args = parser.parse_args(argv)
    build_site(Path(args.site_dir), args.base_url, args.keep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
