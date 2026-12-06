#!/usr/bin/env bash
# Публикация сайта Daily Digest в ветку gh-pages (GitHub Pages).
#
# 1. собирает текущее содержимое gh-pages в отдельный каталог (без checkout);
# 2. подкладывает свежие digest-*.epub и digest-*.meta.json из каталога-аргумента;
# 3. build_site.py удаляет выпуски старше 7 дней и регенерирует
#    latest.json / catalog.json / index.html;
# 4. коммитит и пушит gh-pages (только если есть изменения).
#
# Использование: publish_pages.sh <out_dir>
# Переменные: BASE_URL — публичный URL сайта (обязателен);
#             PUSH=0   — не пушить (локальная отладка).

set -euo pipefail

SRC_DIR="${1:?usage: publish_pages.sh <out_dir>}"
: "${BASE_URL:?need BASE_URL, e.g. https://OWNER.github.io/REPO}"
PUSH="${PUSH:-1}"
KEEP="${KEEP:-7}"
REPO_DIR="$(pwd)"                       # checkout из actions/checkout
SITE_DIR="${RUNNER_TEMP:-$(mktemp -d)}/daily-digest-site"
rm -rf "$SITE_DIR"
mkdir -p "$SITE_DIR"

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

# 2. Свежий выпуск
cp -v "$SRC_DIR"/digest-*.epub "$SITE_DIR"/
cp -v "$SRC_DIR"/digest-*.meta.json "$SITE_DIR"/ 2>/dev/null || true

# 3. Ретеншн и индексы
python "$(dirname "$0")/../../generator/build_site.py" "$SITE_DIR" \
  --base-url "$BASE_URL" --keep "$KEEP"

[ "$PUSH" = "1" ] || { echo "PUSH=0 — только сборка, пуш пропущен"; exit 0; }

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
