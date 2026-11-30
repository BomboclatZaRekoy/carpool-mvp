/* Интерфейс: экраны, маршрутизация по адресу после # и обработка состояний
   loading / success / error. Данные берутся только через window.api. */
(function () {
  'use strict';

  const cfg = window.APP_CONFIG;
  const api = window.api;
  const session = window.session;
  const $app = document.getElementById('app');

  /* ---------- Вспомогательные функции ---------- */
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const fmtDate = (iso) => {
    const d = new Date(iso);
    return isNaN(d) ? '—' : d.toLocaleString('ru-RU', { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' });
  };
  const fmtPrice = (p) => (p == null || p === '' ? 'Цена не указана' : Number(p) === 0 ? 'Бесплатно' : Number(p) + ' ₽');
  const todayStr = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  const nowLocalInput = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16);

  const loadingHtml = (text) => '<p class="state" role="status"><span class="spinner" aria-hidden="true"></span>' + esc(text || 'Загрузка…') + '</p>';
  const errorHtml = (msg, retry) => '<div class="state-error" role="alert"><p>' + esc(msg) + '</p>' +
    (retry ? '<button type="button" class="btn btn-secondary" data-retry>Повторить</button>' : '') + '</div>';

  function badgeHtml(t) {
    if (t.status === 'CANCELLED') return '<span class="badge badge-off">Отменена</span>';
    if (t.seatsFree === 0) return '<span class="badge badge-off">Мест нет</span>';
    if (t.seatsFree !== undefined) return '<span class="badge badge-ok">Свободно мест: ' + esc(t.seatsFree) + '</span>';
    return '';
  }
  function tripLinkHtml(t, extra) {
    return '<a class="trip-link" href="#/trip/' + encodeURIComponent(t.id) + '">' +
      '<span class="trip-route">' + esc(t.fromCity) + ' → ' + esc(t.toCity) + '</span>' +
      '<span class="trip-meta">' + esc(fmtDate(t.departureAt)) + '</span>' +
      '<span class="trip-foot"><span class="trip-price">' + esc(fmtPrice(t.price)) + '</span>' + (extra || badgeHtml(t)) + '</span></a>';
  }

  /* ---------- Маршрутизация ---------- */
  let renderId = 0;

  function parseHash() {
    const raw = location.hash.replace(/^#/, '') || '/search';
    const parts = raw.split('?');
    return { path: parts[0], params: new URLSearchParams(parts[1] || '') };
  }
  function navigate(hash) {
    if (location.hash === hash) route(); else location.hash = hash;
  }

  function updateNav(path) {
    const logged = !!session.token;
    document.querySelectorAll('[data-auth]').forEach((el) => { el.hidden = !logged; });
    document.querySelectorAll('[data-route]').forEach((a) => {
      if (a.getAttribute('data-route') === path) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    });
  }

  function route() {
    const my = ++renderId;
    const stale = () => my !== renderId;
    const r = parseHash();
    updateNav(r.path);

    if (!session.token && r.path !== '/login') { navigate('#/login'); return; }
    if (session.token && r.path === '/login') { navigate('#/search'); return; }

    let m;
    if (r.path === '/login') viewLogin(stale, r.params);
    else if (r.path === '/search') viewSearch(stale, r.params);
    else if ((m = r.path.match(/^\/trip\/([^/]+)$/))) viewTrip(stale, decodeURIComponent(m[1]));
    else if (r.path === '/new') viewNew(stale);
    else if (r.path === '/mine') viewMine(stale);
    else $app.innerHTML = '<h1 tabindex="-1">Страница не найдена</h1><p><a href="#/search">Перейти к поиску</a></p>';

    const h1 = $app.querySelector('h1');
    if (h1) h1.focus({ preventScroll: true });
  }

  /* ---------- Экран: вход и регистрация ---------- */
  function viewLogin(stale, params) {
    let mode = 'login';
    const expired = params.get('expired') === '1';

    function render() {
      const reg = mode === 'register';
      $app.innerHTML =
        '<h1 tabindex="-1">' + (reg ? 'Регистрация' : 'Вход') + '</h1>' +
        '<form class="card form form-narrow" id="auth-form" novalidate>' +
          (expired && !reg ? '<p class="msg-error" role="alert">Сессия истекла (токен действует 30 минут). Войдите снова.</p>' : '') +
          (reg ? '<div class="field"><label for="name">Имя</label><input id="name" name="name" autocomplete="name" required></div>' : '') +
          '<div class="field"><label for="email">Email</label><input id="email" name="email" type="email" autocomplete="email" inputmode="email" required></div>' +
          '<div class="field"><label for="password">Пароль</label><input id="password" name="password" type="password" autocomplete="' + (reg ? 'new-password' : 'current-password') + '" required>' +
            (reg ? '<span class="hint">Не короче 8 символов</span>' : '') + '</div>' +
          '<div id="form-msg" aria-live="polite"></div>' +
          '<button class="btn" type="submit">' + (reg ? 'Зарегистрироваться' : 'Войти') + '</button>' +
          '<button class="link-button" type="button" id="switch">' + (reg ? 'Уже есть аккаунт? Войти' : 'Нет аккаунта? Зарегистрироваться') + '</button>' +
        '</form>';

      document.getElementById('switch').addEventListener('click', () => { mode = reg ? 'login' : 'register'; render(); document.querySelector('h1').focus(); });
      document.getElementById('auth-form').addEventListener('submit', onSubmit);
    }

    async function onSubmit(e) {
      e.preventDefault();
      const f = e.target; const msg = document.getElementById('form-msg'); const btn = f.querySelector('button[type=submit]');
      const data = { email: f.email.value.trim(), password: f.password.value, name: f.name ? f.name.value.trim() : '' };
      if (!data.email || !data.password || (mode === 'register' && !data.name)) {
        msg.innerHTML = '<p class="msg-error" role="alert">Заполните все поля.</p>'; return;
      }
      btn.disabled = true; msg.innerHTML = loadingHtml('Подождите…');
      try {
        if (mode === 'register') await api.register(data);
        await api.login(data);
        if (stale()) return;
        navigate('#/search');
      } catch (err) {
        if (stale()) return;
        msg.innerHTML = errorHtml(err.message, false);
        btn.disabled = false;
      }
    }
    render();
  }

  /* ---------- Экран: поиск (форма + список) ---------- */
  function viewSearch(stale, params) {
    const q = { from: params.get('from') || '', to: params.get('to') || '', date: params.get('date') || todayStr() };
    $app.innerHTML =
      '<h1 tabindex="-1">Поиск поездки</h1>' +
      '<form class="card form search-form" id="search-form">' +
        '<div class="field"><label for="from">Откуда</label><input id="from" name="from" value="' + esc(q.from) + '" autocomplete="off" required placeholder="Москва"></div>' +
        '<div class="field"><label for="to">Куда</label><input id="to" name="to" value="' + esc(q.to) + '" autocomplete="off" required placeholder="Тула"></div>' +
        '<div class="field"><label for="date">Дата</label><input id="date" name="date" type="date" value="' + esc(q.date) + '" required></div>' +
        '<button class="btn" type="submit">Найти</button>' +
      '</form>' +
      '<div id="results" aria-live="polite"><p class="state">Укажите маршрут и дату, чтобы увидеть поездки.</p></div>';

    document.getElementById('search-form').addEventListener('submit', (e) => {
      e.preventDefault();
      const f = e.target;
      const p = new URLSearchParams({ from: f.from.value.trim(), to: f.to.value.trim(), date: f.date.value });
      navigate('#/search?' + p.toString());
    });

    if (q.from && q.to && q.date) runSearch(stale, q);
  }

  async function runSearch(stale, q) {
    const box = document.getElementById('results');
    box.innerHTML = loadingHtml('Ищем поездки…');
    try {
      const trips = await api.searchTrips(q);
      if (stale()) return;
      if (!trips.length) { box.innerHTML = '<p class="state">Подходящих поездок не найдено. Попробуйте другую дату.</p>'; return; }
      box.innerHTML = '<p class="hint">Найдено поездок: ' + trips.length + '</p><ul class="trips">' +
        trips.map((t) => '<li class="trip-item">' + tripLinkHtml(t) + '</li>').join('') + '</ul>';
    } catch (err) {
      if (stale()) return;
      box.innerHTML = errorHtml(err.message, true);
      box.querySelector('[data-retry]').addEventListener('click', () => runSearch(stale, q));
    }
  }

  /* ---------- Экран: карточка поездки и бронирование ---------- */
  async function viewTrip(stale, id) {
    $app.innerHTML = '<a class="back-link" href="#/search">← К поиску</a>' + loadingHtml('Загружаем поездку…');
    await loadTrip(stale, id, null);
  }

  async function loadTrip(stale, id, flash) {
    try {
      const t = await api.getTrip(id);
      if (stale()) return;
      renderTrip(stale, t, flash);
    } catch (err) {
      if (stale()) return;
      $app.innerHTML = '<a class="back-link" href="#/search">← К поиску</a>' + errorHtml(err.message, true);
      $app.querySelector('[data-retry]').addEventListener('click', () => viewTrip(stale, id));
    }
  }

  function renderTrip(stale, t, flash) {
    const canBook = t.status !== 'CANCELLED' && (t.seatsFree === undefined || t.seatsFree > 0);
    const max = t.seatsFree !== undefined ? t.seatsFree : 8;
    $app.innerHTML =
      '<a class="back-link" href="#/search">← К поиску</a>' +
      '<article class="card">' +
        '<h1 tabindex="-1">' + esc(t.fromCity) + ' → ' + esc(t.toCity) + '</h1>' +
        '<dl class="facts">' +
          '<div><dt>Отправление</dt><dd>' + esc(fmtDate(t.departureAt)) + '</dd></div>' +
          '<div><dt>Цена за место</dt><dd>' + esc(fmtPrice(t.price)) + '</dd></div>' +
          '<div><dt>Свободных мест</dt><dd>' + (t.seatsFree !== undefined ? esc(t.seatsFree) + (t.seatsTotal !== undefined ? ' из ' + esc(t.seatsTotal) : '') : '—') + '</dd></div>' +
          (t.driverName ? '<div><dt>Водитель</dt><dd>' + esc(t.driverName) + '</dd></div>' : '') +
          (t.comment ? '<div><dt>Комментарий</dt><dd>' + esc(t.comment) + '</dd></div>' : '') +
        '</dl>' +
        '<div id="flash" aria-live="polite">' + (flash ? '<p class="msg-ok" role="status">' + esc(flash) + '</p>' : '') + '</div>' +
        (canBook
          ? '<form class="book-box" id="book-form"><div class="field"><label for="seats">Сколько мест забронировать</label>' +
            '<input id="seats" name="seats" type="number" min="1" max="' + esc(max) + '" step="1" value="1" inputmode="numeric" required></div>' +
            '<button class="btn" type="submit">Забронировать</button></form>'
          : '<p class="state">' + (t.status === 'CANCELLED' ? 'Поездка отменена.' : 'Свободных мест нет.') + '</p>') +
      '</article>';

    const form = document.getElementById('book-form');
    if (!form) return;
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const seats = Number(form.seats.value);
      const flashBox = document.getElementById('flash'); const btn = form.querySelector('button');
      if (!Number.isInteger(seats) || seats < 1 || seats > max) {
        flashBox.innerHTML = '<p class="msg-error" role="alert">Укажите число мест от 1 до ' + esc(max) + '.</p>'; return;
      }
      btn.disabled = true; flashBox.innerHTML = loadingHtml('Бронируем…');
      try {
        await api.bookTrip(t.id, seats);
        if (stale()) return;
        await loadTrip(stale, t.id, 'Место забронировано. Мест в брони: ' + seats + '.');
      } catch (err) {
        if (stale()) return;
        flashBox.innerHTML = errorHtml(err.message, false);   // например, 409: «Недостаточно свободных мест: осталось 1»
        btn.disabled = false;
      }
    });
  }

  /* ---------- Экран: создание поездки (форма) ---------- */
  function viewNew(stale) {
    $app.innerHTML =
      '<h1 tabindex="-1">Новая поездка</h1>' +
      '<form class="card form form-wide" id="trip-form" novalidate>' +
        '<div class="field"><label for="fromCity">Откуда</label><input id="fromCity" name="fromCity" required autocomplete="off"></div>' +
        '<div class="field"><label for="toCity">Куда</label><input id="toCity" name="toCity" required autocomplete="off"></div>' +
        '<div class="field"><label for="departureAt">Дата и время отправления</label><input id="departureAt" name="departureAt" type="datetime-local" min="' + nowLocalInput() + '" required></div>' +
        '<div class="field"><label for="seatsTotal">Количество мест</label><input id="seatsTotal" name="seatsTotal" type="number" min="1" max="8" step="1" value="3" inputmode="numeric" required><span class="hint">От 1 до 8</span></div>' +
        '<div class="field"><label for="price">Цена за место, ₽</label><input id="price" name="price" type="number" min="0" step="1" inputmode="numeric"><span class="hint">Необязательно</span></div>' +
        '<div class="field field-full"><label for="comment">Комментарий</label><textarea id="comment" name="comment" maxlength="300"></textarea><span class="hint">Необязательно</span></div>' +
        '<div class="field-full" id="form-msg" aria-live="polite"></div>' +
        '<div class="field-full"><button class="btn" type="submit">Опубликовать поездку</button></div>' +
      '</form>';

    const form = document.getElementById('trip-form');
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const msg = document.getElementById('form-msg'); const btn = form.querySelector('button[type=submit]');
      const d = {
        fromCity: form.fromCity.value.trim(), toCity: form.toCity.value.trim(),
        departureAt: form.departureAt.value ? new Date(form.departureAt.value).toISOString() : '',
        seatsTotal: Number(form.seatsTotal.value), price: form.price.value === '' ? '' : Number(form.price.value),
        comment: form.comment.value.trim(),
      };
      const errors = [];
      if (!d.fromCity) errors.push('Укажите, откуда выезжаете.');
      if (!d.toCity) errors.push('Укажите, куда едете.');
      if (d.fromCity && d.toCity && d.fromCity.toLowerCase() === d.toCity.toLowerCase()) errors.push('Пункты отправления и прибытия должны отличаться.');
      if (!d.departureAt) errors.push('Укажите дату и время отправления.');
      else if (new Date(d.departureAt) <= new Date()) errors.push('Время отправления должно быть в будущем.');
      if (!Number.isInteger(d.seatsTotal) || d.seatsTotal < 1 || d.seatsTotal > 8) errors.push('Число мест: от 1 до 8.');
      if (d.price !== '' && (!(d.price >= 0))) errors.push('Цена не может быть отрицательной.');
      if (errors.length) {
        msg.innerHTML = '<div class="msg-error" role="alert"><ul>' + errors.map((x) => '<li>' + esc(x) + '</li>').join('') + '</ul></div>'; return;
      }
      btn.disabled = true; msg.innerHTML = loadingHtml('Сохраняем…');
      try {
        const t = await api.createTrip(d);
        if (stale()) return;
        navigate(t && t.id !== undefined ? '#/trip/' + encodeURIComponent(t.id) : '#/mine');
      } catch (err) {
        if (stale()) return;
        msg.innerHTML = errorHtml(err.message, false);
        btn.disabled = false;
      }
    });
  }

  /* ---------- Экран: мои поездки и брони ---------- */
  function viewMine(stale) {
    $app.innerHTML =
      '<h1 tabindex="-1">Мои поездки</h1>' +
      '<section aria-labelledby="h-driver"><h2 id="h-driver">Я водитель</h2><div id="my-trips" aria-live="polite">' + loadingHtml() + '</div></section>' +
      '<section aria-labelledby="h-pass"><h2 id="h-pass">Я пассажир</h2><div id="my-bookings" aria-live="polite">' + loadingHtml() + '</div></section>';
    loadMyTrips(stale); loadMyBookings(stale);
  }

  async function loadMyTrips(stale) {
    const box = document.getElementById('my-trips');
    box.innerHTML = loadingHtml();
    try {
      const trips = await api.myTrips();
      if (stale()) return;
      if (!trips.length) { box.innerHTML = '<p class="state">Вы пока не создавали поездок. <a href="#/new">Создать поездку</a></p>'; return; }
      box.innerHTML = '<ul class="trips">' + trips.map((t) =>
        '<li class="trip-item">' + tripLinkHtml(t) +
        '<div class="trip-actions"><button type="button" class="btn btn-danger" data-del="' + esc(t.id) + '">Удалить</button></div></li>').join('') + '</ul>';
      box.querySelectorAll('[data-del]').forEach((b) => b.addEventListener('click', async () => {
        if (!confirm('Удалить поездку? Брони пассажиров тоже будут удалены.')) return;
        b.disabled = true;
        try { await api.deleteTrip(b.getAttribute('data-del')); if (!stale()) loadMyTrips(stale); }
        catch (err) { if (!stale()) { box.insertAdjacentHTML('afterbegin', errorHtml(err.message, false)); b.disabled = false; } }
      }));
    } catch (err) {
      if (stale()) return;
      box.innerHTML = errorHtml(err.message, true);
      box.querySelector('[data-retry]').addEventListener('click', () => loadMyTrips(stale));
    }
  }

  async function loadMyBookings(stale) {
    const box = document.getElementById('my-bookings');
    box.innerHTML = loadingHtml();
    try {
      const list = await api.myBookings();
      if (stale()) return;
      if (!list.length) { box.innerHTML = '<p class="state">Броней пока нет. <a href="#/search">Найти поездку</a></p>'; return; }
      box.innerHTML = '<ul class="trips">' + list.map((b) =>
        '<li class="trip-item">' + tripLinkHtml(b.trip, '<span class="badge badge-ok">Мест в брони: ' + esc(b.seats) + '</span>') +
        '<div class="trip-actions"><button type="button" class="btn btn-danger" data-cancel="' + esc(b.tripId) + '">Отменить бронь</button></div></li>').join('') + '</ul>';
      box.querySelectorAll('[data-cancel]').forEach((btn) => btn.addEventListener('click', async () => {
        btn.disabled = true;
        try { await api.cancelBooking(btn.getAttribute('data-cancel')); if (!stale()) loadMyBookings(stale); }
        catch (err) { if (!stale()) { box.insertAdjacentHTML('afterbegin', errorHtml(err.message, false)); btn.disabled = false; } }
      }));
    } catch (err) {
      if (stale()) return;
      box.innerHTML = errorHtml(err.message, true);
      box.querySelector('[data-retry]').addEventListener('click', () => loadMyBookings(stale));
    }
  }

  /* ---------- Состояние сервера в подвале ---------- */
  async function checkServer() {
    const el = document.getElementById('server-status');
    try {
      await api.health();
      el.innerHTML = '<span class="dot up" aria-hidden="true"></span>Сервер: ' + (cfg.DEMO_MODE ? 'демо-режим' : 'доступен');
    } catch (e) {
      el.innerHTML = '<span class="dot down" aria-hidden="true"></span>Сервер недоступен';
    }
  }

  /* ---------- Запуск ---------- */
  document.getElementById('demo-banner').hidden = !cfg.DEMO_MODE;
  document.getElementById('logout').addEventListener('click', () => { session.clear(); navigate('#/login'); });
  window.addEventListener('session-expired', () => { navigate('#/login?expired=1'); });
  window.addEventListener('hashchange', route);
  checkServer();
  route();
})();
