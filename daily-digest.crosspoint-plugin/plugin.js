// Daily Digest — браузерный плагин CrossPoint (Xteink X4 Pro, прошивка 2.0.0).
//
// Раз в сутки GitHub Action собирает EPUB-дайджест и публикует его на
// GitHub Pages. Этот плагин: показывает дату свежего выпуска (latest.json),
// по кнопке скачивает EPUB на SD-карту (fetchToSd — без лимита 256 КБ
// writeFile и без лимита 32 КБ relay), ведёт список локальных выпусков
// за последние 7 дней и удаляет более старые.
//
// Сеть — ТОЛЬКО по действию пользователя: открытие страницы (крошечный
// GET latest.json) и нажатие кнопки «Скачать». Никакого sleep.enter.download.

// ─── НАСТРОЙКА ───────────────────────────────────────────────────────────────
// Базовый URL вашего сайта GitHub Pages. После форка замените OWNER
// (и REPO, если имя репозитория отличается от daily-digest).
var PAGES_BASE = 'https://lutijdxgod.github.io/daily-digest';

// Куда складывать выпуски. ВАЖНО: библиотека читалки не индексирует скрытые
// папки (начинающиеся с точки: /.crosspoint/...), поэтому книги кладём
// в обычную видимую папку в корне SD — только так выпуск виден в Library.
var STORAGE_DIR = '/Digest';

// Сколько выпусков хранить на SD-карте (по дате в имени файла).
var KEEP_ISSUES = 7;

var FILE_RE = /^digest-(\d{4})-(\d{2})-(\d{2})\.epub$/;
var MONTHS_RU = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня',
  'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];

// registerPlugin — строго СИНХРОННО на топ-уровне скрипта.
CrossPoint.registerPlugin(async function (container, api) {
  var latest = null;      // содержимое latest.json
  var busy = false;       // защита от двойного нажатия

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  // «2026-12-07» → «7 декабря 2026». Дата из строки — никаких вычислений
  // от «сейчас» на устройстве.
  function ruDate(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || '');
    if (!m) return iso || '';
    var mon = MONTHS_RU[parseInt(m[2], 10) - 1] || m[2];
    return parseInt(m[3], 10) + ' ' + mon + ' ' + m[1];
  }

  function kb(bytes) {
    if (!bytes && bytes !== 0) return '';
    return (bytes / 1024).toFixed(bytes < 1024 * 10 ? 1 : 0) + ' КБ';
  }

  function fileDate(name) {
    var m = FILE_RE.exec(name);
    return m ? m[1] + '-' + m[2] + '-' + m[3] : '';
  }

  // ── сеть: latest.json через relay (тело < 1 КБ, лимит 32 КБ не мешает) ──

  async function fetchLatest() {
    var r;
    try {
      r = await api.relay('GET', PAGES_BASE + '/latest.json', {}, '');
    } catch (e) {
      throw new Error('читалка недоступна для relay: ' + (e && e.message ? e.message : e));
    }
    if (r.status === 404) {
      throw new Error('выпуск ещё не опубликован — проверьте, что GitHub Action уже отработал');
    }
    if (r.status !== 200) {
      throw new Error('HTTP ' + r.status + ' от ' + PAGES_BASE + '/latest.json');
    }
    try {
      var j = JSON.parse(r.body);
    } catch (e) {
      throw new Error('latest.json не читается (ответ не JSON)');
    }
    if (!j || !j.date || !j.file) {
      throw new Error('latest.json без полей date/file');
    }
    return j;
  }

  // ── локальные файлы через same-origin эндпоинты прошивки ──

  async function listLocal() {
    var r = await fetch('/api/files?path=' + encodeURIComponent(STORAGE_DIR));
    if (!r.ok) throw new Error('не могу прочитать папку ' + STORAGE_DIR + ' (HTTP ' + r.status + ')');
    var j = await r.json();
    var entries = Array.isArray(j) ? j : (Array.isArray(j.items) ? j.items : []);
    return entries
      .filter(function (e) { return e && !e.isDirectory && FILE_RE.test(e.name); })
      .map(function (e) { return { name: e.name, size: e.size || 0 }; })
      .sort(function (a, b) { return a.name < b.name ? 1 : a.name > b.name ? -1 : 0; });
  }

  async function deleteFile(name) {
    var r = await fetch('/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: 'path=' + encodeURIComponent(STORAGE_DIR + '/' + name)
    });
    if (!r.ok) throw new Error('удаление ' + name + ': HTTP ' + r.status);
  }

  // Оставить KEEP_ISSUES самых свежих выпусков (по дате в имени).
  async function pruneOld() {
    var files = await listLocal();
    var victims = files.slice(KEEP_ISSUES);
    for (var i = 0; i < victims.length; i++) {
      await deleteFile(victims[i].name);
    }
    return victims.length;
  }

  // ── UI ──

  container.innerHTML =
    '<h2>Daily Digest</h2>' +
    '<p class="status" id="dd-latest">Узнаю свежий выпуск…</p>' +
    '<div class="setting-row"><div class="setting-name">Свежий выпуск</div>' +
    '<div class="setting-control">' +
    '<button class="btn" id="dd-download" disabled>Скачать свежий выпуск</button> ' +
    '<button class="btn btn-small" id="dd-refresh" title="Перечитать latest.json">Обновить</button>' +
    '</div></div>' +
    '<p class="status" id="dd-status"></p>' +
    '<h3>Сохранённые выпуски (в ' + esc(STORAGE_DIR) + ')</h3>' +
    '<div id="dd-files"><p class="status">Читаю папку…</p></div>' +
    '<p class="status" style="color:var(--muted-color)">Выпуски лежат на SD: ' +
    esc(STORAGE_DIR) + '/digest-ГГГГ-ММ-ДД.epub и видны в Library ' +
    'читалки; «Открыть» здесь скачивает файл на телефон.</p>';

  var elLatest = container.querySelector('#dd-latest');
  var elStatus = container.querySelector('#dd-status');
  var elFiles = container.querySelector('#dd-files');
  var btnDownload = container.querySelector('#dd-download');

  function status(msg, isError) {
    elStatus.textContent = msg || '';
    elStatus.style.color = isError ? 'var(--danger-color)' : 'var(--success-color)';
    if (!msg) elStatus.style.color = '';
  }

  function renderLatest() {
    if (!latest) return;
    var bits = ['Свежий выпуск: ' + ruDate(latest.date) + ' (материалы за ' + ruDate(latest.covers || latest.date) + ')'];
    if (latest.articles != null) bits.push(latest.articles + ' ст.');
    elLatest.textContent = bits.join(' · ');
    btnDownload.disabled = busy;
    btnDownload.textContent = 'Скачать выпуск за ' + ruDate(latest.date);
  }

  function renderFiles(files, note) {
    if (!files.length) {
      elFiles.innerHTML = '<div class="empty-state">Пока ничего не скачано.</div>';
    } else {
      var rows = files.map(function (f) {
        var p = encodeURIComponent(STORAGE_DIR + '/' + f.name);
        return '<div class="setting-row"><div class="setting-name">' +
          esc(ruDate(fileDate(f.name))) + '</div>' +
          '<div class="setting-control">' +
          '<span class="status">' + kb(f.size) + '</span> ' +
          '<a class="btn btn-small" href="/download?path=' + p + '">Открыть</a> ' +
          '<button class="btn btn-small btn-danger" data-del="' + esc(f.name) + '">Удалить</button>' +
          '</div></div>';
      }).join('');
      elFiles.innerHTML = rows + (note ? '<p class="status" style="color:var(--muted-color)">' + esc(note) + '</p>' : '');
      elFiles.querySelectorAll('[data-del]').forEach(function (b) {
        b.addEventListener('click', async function () {
          b.disabled = true;
          try {
            await deleteFile(b.getAttribute('data-del'));
            status('Выпуск удалён.');
            await refreshFiles();
          } catch (e) {
            status('Ошибка: ' + e.message, true);
            b.disabled = false;
          }
        });
      });
    }
  }

  async function refreshFiles(note) {
    try {
      renderFiles(await listLocal(), note);
    } catch (e) {
      elFiles.innerHTML = '<p class="status" style="color:var(--danger-color)">Ошибка списка: ' + esc(e.message) + '</p>';
    }
  }

  async function refreshLatest(silent) {
    try {
      latest = await fetchLatest();
      renderLatest();
      if (!silent) status('');
    } catch (e) {
      latest = null;
      elLatest.textContent = 'Свежий выпуск: неизвестно';
      btnDownload.disabled = true;
      if (!silent) status('Ошибка: ' + e.message, true);
      else elLatest.textContent += ' — ' + e.message;
    }
  }

  // ── кнопка «Скачать»: latest.json → fetchToSd → чистка старых → список ──

  btnDownload.addEventListener('click', async function () {
    if (busy || !latest) return;
    busy = true;
    btnDownload.disabled = true;
    status('Скачиваю ' + latest.file + '…', false);
    elStatus.style.color = 'var(--muted-color)';
    try {
      // Перечитываем latest.json: вдруг Action успел опубликовать новый выпуск.
      latest = await fetchLatest();
      renderLatest();

      var url = latest.url && latest.url.indexOf('http') === 0 ? latest.url : PAGES_BASE + '/' + latest.file;
      var dest = STORAGE_DIR + '/' + latest.file;

      // fetchToSd — прямая загрузка на SD, без лимитов relay/writeFile.
      var res = await api.fetchToSd(url, dest, {});
      if (!res || res.status !== 200 || res.complete === false) {
        throw new Error('HTTP ' + (res && res.status) + (res && res.complete === false ? ' (обрыв)' : '') +
          ' от ' + url);
      }

      var pruned = 0;
      try { pruned = await pruneOld(); } catch (e) { /* чистка не должна ронять успех */ }
      status('Готово: ' + ruDate(latest.date) + ' — ' + kb(res.bytes) +
        (pruned ? ' (старых выпусков удалено: ' + pruned + ')' : '') +
        '. Читайте в библиотеке читалки.');
      await refreshFiles();
    } catch (e) {
      status('Не удалось скачать: ' + e.message, true);
    } finally {
      busy = false;
      btnDownload.disabled = !latest;
    }
  });

  container.querySelector('#dd-refresh').addEventListener('click', function () {
    refreshLatest(false);
  });

  // Первый рендер: маленький GET latest.json + список локальных файлов.
  refreshLatest(true);
  refreshFiles();
});
