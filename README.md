# Daily Digest — плагин для читалки Xteink X4 Pro (CrossPoint 2.0.0)

Раз в сутки **GitHub Action** собирает EPUB-дайджест статей и публикует его на
**GitHub Pages**. Плагин на читалке по нажатию одной кнопки скачивает свежий
выпуск на SD-карту — читаете штатной читалкой. Старые выпуски (старше 7 дней)
удаляются и на сайте, и на SD-карте.

Никаких своих серверов, никакого ИИ в отборе (только freshness и простые
текстовые фильтры), никакой сети в фоне — только по нажатию кнопки.

## Что попадает в выпуск

| Секция EPUB | Источник | Отбор |
|---|---|---|
| Anthropic Engineering | [комьюнити-RSS](https://raw.githubusercontent.com/Olshansk/rss-feeds/main/feeds/feed_anthropic_engineering.xml) | все записи за предыдущий день (UTC) |
| OpenAI News | `https://openai.com/news/rss.xml` | все записи за предыдущий день (UTC) |
| Model Releases (last 7 days) | OpenAI + HF Blog (+ Anthropic) | записи за 7 дней со словами `model / release / announce / launch / preview / available` в заголовке или описании, **не более 3 самых свежих** |
| Hugging Face Blog | `https://huggingface.co/blog/feed.xml` | все записи за предыдущий день (UTC) |
| Strength Science (PubMed) | ваш PubMed-RSS (см. ниже) | **1 самая свежая** запись |

Пустой источник ≠ ошибка: секции просто не будет, сборка не падает.
Полнота текстов: если фид не несёт статьи целиком (HF Blog отдаёт только
заголовки, OpenAI — короткую аннотацию), Action докачивает страницу и
извлекает контент. Для PubMed берётся бесплатный полный текст из
Europe PMC, если он там есть; иначе — абстракт с пометкой.
Каждая статья — отдельный документ EPUB (подглава в оглавлении), секция —
глава верхнего уровня. Картинок и мультимедиа нет, только текст; стили
минимальные, для e-ink.

Вся дата и логика «предыдущего дня» вычисляется в Action на момент генерации
(03:00 UTC), на устройстве никаких «сейчас»-вычислений нет.

## Структура репозитория

```
daily-digest/
├── .github/workflows/digest.yml        # сборка+публикация (cron 0 3 * * * + ручной запуск)
├── .github/scripts/publish_pages.sh    # публикация ветки gh-pages (хранит 7 дней)
├── generator/
│   ├── generate_digest.py              # фиды → digest-YYYY-MM-DD.epub + .meta.json
│   ├── build_site.py                   # latest.json / catalog.json / index.html + чистка
│   ├── fixtures/ и test_digest.py      # оффлайн-тесты (pytest)
└── daily-digest.crosspoint-plugin/     # сам плагин CrossPoint
    ├── manifest.json
    ├── plugin.js                       # страница плагина (веб-интерфейс читалки)
    ├── device.json                     # каталог «скачать прямо на читалке»
    └── README.md                       # описание, которое видно на устройстве
```

## Разовая настройка (10 минут)

### 1. Репозиторий

Форкните/создайте публичный репозиторий с этим содержимым (бесплатный GitHub
Actions и Pages работают только для публичных репозиториев).

### 2. URL PubMed-RSS (один раз)

1. Откройте <https://pubmed.ncbi.nlm.nih.gov> и выполните поиск:
   ```
   ("resistance training"[MeSH Terms] OR "strength training"[tiab] OR "hypertrophy"[tiab]) AND (review[pt] OR systematic review[pt] OR randomized controlled trial[pt])
   ```
2. Под строкой поиска нажмите **Create RSS**, оставьте умолчания, нажмите
   **Create RSS**.
3. Скопируйте появившийся **RSS URL** вида
   `https://pubmed.ncbi.nlm.nih.gov/rss/search/ABC123.../?limit=15&utm_campaign=...`
   (важна часть с `rss_guid`).
4. В GitHub: **Settings → Secrets and variables → Actions → Variables →
   New repository variable**: имя `PUBMED_RSS_URL`, значение — скопированный URL.

Без этой переменной секция PubMed просто пропускается (в логе будет WARN).

### 3. Вписать адрес сайта в плагин

После первого запуска Action выпуск будет доступен по адресу
`https://ВАШ_ЛОГИН.github.io/ИМЯ_РЕПО/`. Впишите его в два места:

- `daily-digest.crosspoint-plugin/plugin.js` — константа `PAGES_BASE` вверху;
- `daily-digest.crosspoint-plugin/device.json` — ключ `browse.url`.

(Если репозиторий называется `daily-digest`, достаточно заменить только `OWNER`.)

### 4. Первый запуск и включение Pages

1. **Actions → Daily Digest → Run workflow → Run** (без даты — возьмётся сегодня).
2. Дождитесь зелёной сборки: в артефактах будет EPUB, а в репозитории появится
   ветка `gh-pages`.
3. **Settings → Pages**: Source = *Deploy from a branch*, ветка `gh-pages`,
   папка `/ (root)` → Save.
4. Проверьте в браузере: `https://ВАШ_ЛОГИН.github.io/ИМЯ_РЕПО/latest.json` —
   должен открыться JSON с датой выпуска.

Дальше Action сам ходит по расписанию `0 3 * * *` (03:00 UTC) и держит на
сайте только 7 последних выпусков.

### 5. Установка плагина на читалку

Скопируйте **содержимое** папки `daily-digest.crosspoint-plugin/` на SD-карту в
`/.crosspoint/plugins/daily-digest/` (или `/plugins/daily-digest/`):

```
/.crosspoint/plugins/daily-digest/manifest.json
/.crosspoint/plugins/daily-digest/plugin.js
/.crosspoint/plugins/daily-digest/device.json
/.crosspoint/plugins/daily-digest/README.md
```

На читалке: **Settings → Connectivity → Plugins** → включить Daily Digest.
На Home появится пункт **Plugins**.

## Как пользоваться

**С телефона** (основной сценарий): включите Wi-Fi читалки → откройте её
веб-интерфейс (`crosspoint.local` или IP с экрана) → страница **Plugins** →
карточка **Daily Digest**:

- дата свежего выпуска (из `latest.json`) и число статей;
- кнопка **«Скачать выпуск за …»** — EPUB пишется на SD через `fetchToSd`
  (без лимита 256 КБ `writeFile` и 32 КБ relay) в папку `/Digest` на SD
  (обычную, не скрытую — библиотека читалки не индексирует папки с точкой,
  поэтому из папки плагина `/.crosspoint/...` книги в Library не видны);
- список сохранённых выпусков с размерами: **Открыть** (скачать на телефон)
  и **Удалить**;
- при каждом скачивании файлы старше 7 дней удаляются автоматически.

Скачанный выпуск появляется в библиотеке читалки (Library) — книга
кладётся в видимую папку `/Digest`, а `fetchToSd`
помечает индекс библиотеки устаревшим, читалка пересканирует.

**На самой читалке**: Home → Plugins → Daily Digest — список выпусков за
неделю; выбор скачивает EPUB по Wi-Fi. Удаление старых выпусков выполняется
со страницы плагина на телефоне (на устройстве код не исполняется).

## Локальная разработка

```bash
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r generator/requirements.txt pytest

pytest generator/                     # 13 оффлайн-тестов на fixtures
python generator/generate_digest.py --out out --date 2026-12-07   # живой прогон
node --check daily-digest.crosspoint-plugin/plugin.js             # синтаксис
```

Публикацию ветки gh-pages можно прогнать локально без пуша:
`BASE_URL=https://x.example PUSH=0 bash .github/scripts/publish_pages.sh out`.

## Если что-то не работает

| Симптом | Причина/решение |
|---|---|
| `latest.json` не открывается | Action ещё не запускали; Pages указан не на `gh-pages`; опечатка в адресе |
| Карточка: «выпуск ещё не опубликован» | `PAGES_BASE` в plugin.js не совпадает с адресом сайта |
| Секции PubMed нет | не задана переменная `PUBMED_RSS_URL` (см. шаг 2) или фид недоступен |
| Скачивание с читалки падает | Wi-Fi выключен; на чталке открыт Home → Plugins → Daily Digest и нажат выпуск |
| Хочу перевыпуск за дату | Actions → Daily Digest → Run workflow → укажите дату `YYYY-MM-DD` |

Логи сборки: Actions → Daily Digest → последний запуск. Логи на устройстве
(при наличии serial-консоли): теги `[PCAT]` (каталог), `[WEB]` (веб-сервер).

## Ограничения (сознательные)

- Скачивание — только по явному нажатию; никакого `sleep.enter.download` и
  сети в момент засыпания читалки.
- Никакого ИИ/AI API: отбор — freshness + подстрочный фильтр ключевых слов.
- Только GitHub: Actions (сборка) + Pages (хостинг). Своих серверов нет.
- Ретеншн 7 дней — и на сайте (`build_site.py`), и на SD (плагин).
- EPUB: без обложек, картинок и цветов; шрифт — по настройкам читалки.
