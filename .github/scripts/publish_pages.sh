#!/usr/bin/env bash
# Полный цикл выпуска Daily Digest:
#   1. собирает текущее содержимое gh-pages в отдельный каталог (без checkout);
#   2. генерирует свежий EPUB; generate_digest.py читает из этого каталога
#      меты прошлых выпусков и НЕ берёт статьи, уже публиковавшиеся ранее
#      (анонсы моделей и PubMed не повторяются день за днём);
#   3. build_site.py: удаление выпусков старше 7 дней, регенерация
#      latest.json / catalog.json / index.html;
#   4. коммит и пуш gh-pages (только если есть изменения).
#
# Использование: publish_pages.sh [issue_date YYYY-MM-DD]
# Переменные: BASE_URL (обязателен), PUBMED_RSS_URL, ISSUE_DATE,
#             PUSH=0 — не пушить (локальная отладка), KEEP (по умолчанию 7).

set -euo pipefail

: "${BASE_URL:?need BASE_URL, e.g. https://OWNER.github.io/REPO}"
PUSH="${PUSH:-1}"
KEEP="${KEEP:-7}"
ISSUE_DATE="${1:-${ISSUE_DATE:-}}"
REPO_DIR="$(pwd)"
TMPROOT="${RUNNER_TEMP:-$(mktemp -d)}"
SITE_DIR="$TMPROOT/daily-digest-site"
OUT_DIR="$TMPROOT/daily-digest-out"
ART_DIR="$TMPROOT/daily-digest-artifact"
rm -rf "$SITE_DIR" "$OUT_DIR" "$ART_DIR"
mkdir -p "$SITE_DIR" "$OUT_DIR" "$ART_DIR"

DATE_ARG=()
[ -n "$ISSUE_DATE" ] && DATE_ARG=(--date "$ISSUE_DATE")

git config user.name  "${GIT_AUTHOR_NAME:-github-actions[bot]}"
git config user.email "${GIT_AUTHOR_EMAIL:-41898282+github-actions[bot]@users.noreply.github.com}"

# 1. Текущее содержимое сайта (если ветка уже была)
if git ls-remote --exit-code --heads origin gh-pages >/dev/null 2>&1; then
  echo "::group::Существующий сайт gh-pages"
  git fetch --no-tags --depth=1 origin gh-pages
  git archive FETCH_HEAD | tar -x -C "$SITE_DIR"
  echo "::endgroup::"
else
  echo "Ветки gh-pages ещё нет — будет создана"
fi

# 2. Генерация с дедупликацией против прошлых выпусков
python "$(dirname "$0")/../../generator/generate_digest.py" \
  --out "$OUT_DIR" --site-dir "$SITE_DIR" \
  ${DATE_ARG[@]+"${DATE_ARG[@]}"}
cp -v "$OUT_DIR"/digest-*.epub "$ART_DIR"/

# 3. Свежий выпуск в каталог сайта + ретеншн и индексы
cp -v "$OUT_DIR"/digest-*.epub "$SITE_DIR"/
cp -v "$OUT_DIR"/digest-*.meta.json "$SITE_DIR"/
python "$(dirname "$0")/../../generator/build_site.py" "$SITE_DIR" \
  --base-url "$BASE_URL" --keep "$KEEP"

if [ "$PUSH" != "1" ]; then
  echo "PUSH=0 — только сборка, пуш пропущен; сайт в $SITE_DIR, артефакт в $ART_DIR"
  exit 0
fi

# 4. Коммит и пуш
cd "$REPO_DIR"
if git show-ref --verify --quiet refs/heads/gh-pages 2>/dev/null || \
   git ls-remote --exit-code --heads origin gh-pages >/dev/null 2>&1; then
  git checkout -B gh-pages origin/gh-pages 2>/dev/null || git checkout -B gh-pages FETCH_HEAD
else
  git checkout --orphan gh-pages
fi
git rm -rf --quiet . 2>/dev/null || true
find . -mindepth 1 -maxdepth 1 -not -name .git -exec rm -rf {} +
cp -a "$SITE_DIR"/. .
git add -A

if git diff --quiet --cached HEAD 2>/dev/null; then
  echo "Нет изменений — пуш не нужен"
else
  git commit -qm "digest: $(date -u +%F) [skip ci]"
  git push origin gh-pages
  echo "Опубликовано: $BASE_URL"
fi
