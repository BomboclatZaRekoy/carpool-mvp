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
    else if (r.path === '/profile') viewProfile(stale);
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

  /* ---------- Экран: поиск (форма + фильтры + список) ---------- */
  function viewSearch(stale, params) {
    const q = {
      from: params.get('from') || '', to: params.get('to') || '', date: params.get('date') || todayStr(),
      sort: params.get('sort') === 'price' ? 'price' : 'time',
      minSeats: params.get('minSeats') || '', maxPrice: params.get('maxPrice') || '',
      timeFrom: params.get('timeFrom') || '', timeTo: params.get('timeTo') || '',
    };
    const filtersOn = hasFilters(q);
    $app.innerHTML =
      '<h1 tabindex="-1">Поиск поездки</h1>' +
      '<form class="card form search-form" id="search-form" novalidate>' +
        '<div class="field"><label for="from">Откуда</label><input id="from" name="from" value="' + esc(q.from) + '" autocomplete="off" required placeholder="Москва"></div>' +
        '<div class="field"><label for="to">Куда</label><input id="to" name="to" value="' + esc(q.to) + '" autocomplete="off" required placeholder="Тула"></div>' +
        '<div class="field"><label for="date">Дата</label><input id="date" name="date" type="date" value="' + esc(q.date) + '" required></div>' +
        '<button class="btn" type="submit">Найти</button>' +
        '<details class="filters field-full"' + (filtersOn ? ' open' : '') + '>' +
          '<summary>Фильтры и сортировка' + (filtersOn ? ' (включены)' : '') + '</summary>' +
          '<div class="filters-grid">' +
            '<div class="field"><label for="sort">Сортировка</label><select id="sort" name="sort">' +
              '<option value="time"' + (q.sort === 'time' ? ' selected' : '') + '>По времени выезда</option>' +
              '<option value="price"' + (q.sort === 'price' ? ' selected' : '') + '>Сначала дешёвые</option></select></div>' +
            '<div class="field"><label for="minSeats">Свободных мест не меньше</label><input id="minSeats" name="minSeats" type="number" min="1" max="8" step="1" inputmode="numeric" value="' + esc(q.minSeats) + '"></div>' +
            '<div class="field"><label for="maxPrice">Цена до, ₽</label><input id="maxPrice" name="maxPrice" type="number" min="0" step="1" inputmode="numeric" value="' + esc(q.maxPrice) + '"><span class="hint">Поездки без цены не показываются</span></div>' +
            '<div class="field"><label for="timeFrom">Выезд не раньше</label><input id="timeFrom" name="timeFrom" type="time" value="' + esc(q.timeFrom) + '"></div>' +
            '<div class="field"><label for="timeTo">Выезд не позже</label><input id="timeTo" name="timeTo" type="time" value="' + esc(q.timeTo) + '"></div>' +
          '</div>' +
          '<div id="filter-msg" aria-live="polite"></div>' +
          '<button class="btn btn-secondary" type="button" id="reset-filters">Сбросить фильтры</button>' +
        '</details>' +
      '</form>' +
      '<div id="results" aria-live="polite"><p class="state">Укажите маршрут и дату, чтобы увидеть поездки.</p></div>';

    const form = document.getElementById('search-form');
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const f = e.target; const el = f.elements; const msg = document.getElementById('filter-msg');
      const minSeats = el.minSeats.value.trim(); const maxPrice = el.maxPrice.value.trim();
      const errors = [];
      if (minSeats !== '' && !(Number.isInteger(Number(minSeats)) && Number(minSeats) >= 1 && Number(minSeats) <= 8)) errors.push('Число мест в фильтре: от 1 до 8.');
      if (maxPrice !== '' && !(Number.isInteger(Number(maxPrice)) && Number(maxPrice) >= 0)) errors.push('Цена в фильтре: целое число не меньше 0.');
      if (el.timeFrom.value && el.timeTo.value && el.timeFrom.value > el.timeTo.value) errors.push('«Выезд не раньше» не может быть позже «Выезд не позже».');
      if (errors.length) {
        msg.innerHTML = '<div class="msg-error" role="alert"><ul>' + errors.map((x) => '<li>' + esc(x) + '</li>').join('') + '</ul></div>';
        f.querySelector('details').open = true;
        return;
      }
      msg.innerHTML = '';
      const p = new URLSearchParams({ from: el.from.value.trim(), to: el.to.value.trim(), date: el.date.value });
      if (el.sort.value !== 'time') p.set('sort', el.sort.value);
      if (minSeats) p.set('minSeats', minSeats);
      if (maxPrice) p.set('maxPrice', maxPrice);
      if (el.timeFrom.value) p.set('timeFrom', el.timeFrom.value);
      if (el.timeTo.value) p.set('timeTo', el.timeTo.value);
      navigate('#/search?' + p.toString());
    });
    document.getElementById('reset-filters').addEventListener('click', () => {
      const el = form.elements;
      el.sort.value = 'time'; el.minSeats.value = ''; el.maxPrice.value = ''; el.timeFrom.value = ''; el.timeTo.value = '';
      form.requestSubmit();
    });

    if (q.from && q.to && q.date) runSearch(stale, q);
  }

  const hasFilters = (q) => q.sort !== 'time' || !!(q.minSeats || q.maxPrice || q.timeFrom || q.timeTo);

  async function runSearch(stale, q) {
    const box = document.getElementById('results');
    box.innerHTML = loadingHtml('Ищем поездки…');
    try {
      const trips = await api.searchTrips(q);
      if (stale()) return;
      if (!trips.length) {
        box.innerHTML = '<p class="state">' + (hasFilters(q)
          ? 'По этим фильтрам ничего не найдено. Смягчите фильтры или попробуйте другую дату.'
          : 'Подходящих поездок не найдено. Попробуйте другую дату.') + '</p>';
        return;
      }
      box.innerHTML = '<p class="hint">Найдено поездок: ' + trips.length +
        (q.sort === 'price' ? ' · сначала дешёвые' : '') + '</p><ul class="trips">' +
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
    const booked = t.mySeats !== undefined && t.mySeats !== null;
    const canBook = t.status !== 'CANCELLED' && !t.isDriver && !booked && (t.seatsFree === undefined || t.seatsFree > 0);
    const max = t.seatsFree !== undefined ? t.seatsFree : 8;

    // Контакт водителя приходит только после брони (NFR-3); до неё показываем подсказку
    let contactFact = '';
    if (t.driverContact !== undefined) {
      contactFact = '<div class="fact-wide"><dt>Контакт водителя</dt><dd>' + (t.driverContact ? esc(t.driverContact) : 'Водитель не указал контакт') + '</dd></div>';
    } else if (!t.isDriver) {
      contactFact = '<div class="fact-wide"><dt>Контакт водителя</dt><dd class="muted-note">Станет виден после бронирования</dd></div>';
    }
    const passengersBlock = t.isDriver
      ? '<section class="passengers" aria-labelledby="h-passengers"><h2 id="h-passengers">Пассажиры</h2>' +
        (t.passengers && t.passengers.length
          ? '<ul class="people">' + t.passengers.map((p) =>
              '<li><strong>' + esc(p.name) + '</strong> · мест: ' + esc(p.seats) + '<br><span class="muted-note">' +
              (p.contact ? 'Контакт: ' + esc(p.contact) : 'Контакт не указан') + '</span></li>').join('') + '</ul>'
          : '<p class="state">Пока никто не забронировал место.</p>') +
        '</section>'
      : '';
    let bookPart;
    if (canBook) {
      bookPart = '<form class="book-box" id="book-form"><div class="field"><label for="seats">Сколько мест забронировать</label>' +
        '<input id="seats" name="seats" type="number" min="1" max="' + esc(max) + '" step="1" value="1" inputmode="numeric" required></div>' +
        '<button class="btn" type="submit">Забронировать</button></form>';
    } else {
      const why = t.status === 'CANCELLED' ? 'Поездка отменена.'
        : t.isDriver ? 'Это ваша поездка: бронировать в ней место нельзя.'
        : booked ? 'У вас уже есть бронь, мест: ' + t.mySeats + '.'
        : 'Свободных мест нет.';
      bookPart = '<p class="state">' + esc(why) + '</p>';
    }

    $app.innerHTML =
      '<a class="back-link" href="#/search">← К поиску</a>' +
      '<article class="card">' +
        '<h1 tabindex="-1">' + esc(t.fromCity) + ' → ' + esc(t.toCity) + '</h1>' +
        '<dl class="facts">' +
          '<div><dt>Отправление</dt><dd>' + esc(fmtDate(t.departureAt)) + '</dd></div>' +
          '<div><dt>Цена за место</dt><dd>' + esc(fmtPrice(t.price)) + '</dd></div>' +
          '<div><dt>Свободных мест</dt><dd>' + (t.seatsFree !== undefined ? esc(t.seatsFree) + (t.seatsTotal !== undefined ? ' из ' + esc(t.seatsTotal) : '') : '—') + '</dd></div>' +
          (t.driverName ? '<div><dt>Водитель</dt><dd>' + esc(t.driverName) + (t.driverRating != null ? ' · ★ ' + esc(t.driverRating) + ' (' + esc(t.driverReviewCount) + ')' : ' · пока без оценок') + '</dd></div>' : '') +
          (t.driverAbout ? '<div class="fact-wide"><dt>О водителе</dt><dd>' + esc(t.driverAbout) + '</dd></div>' : '') +
          contactFact +
          (t.comment ? '<div class="fact-wide"><dt>Комментарий</dt><dd>' + esc(t.comment) + '</dd></div>' : '') +
        '</dl>' +
        '<div id="flash" aria-live="polite">' + (flash ? '<p class="msg-ok" role="status">' + esc(flash) + '</p>' : '') + '</div>' +
        bookPart +
      '</article>' + passengersBlock + '<section class="reviews" id="reviews"><h2>Отзывы о водителе</h2>' + loadingHtml('Загружаем отзывы…') + '</section>';

    loadReviews(stale, t);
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

  async function loadReviews(stale, trip) {
    const box = document.getElementById('reviews');
    if (!box) return;
    try {
      const list = await api.getReviews(trip.id);
      if (stale()) return;
      const items = list.length ? '<ul class="people">' + list.map((r) => '<li><strong>★ ' + esc(r.rating) + '/5</strong> · ' + esc(r.passengerName || 'Пассажир') + (r.comment ? '<br>' + esc(r.comment) : '') + '</li>').join('') + '</ul>' : '<p class="state">Отзывов пока нет.</p>';
      const eligible = trip.mySeats != null && new Date(trip.departureAt) <= new Date() && !trip.isDriver && !trip.hasReviewed;
      box.innerHTML = '<h2>Отзывы о водителе</h2>' + items + (eligible ? '<form class="card form form-narrow" id="review-form"><h3>Оставить отзыв</h3><div class="field"><label for="review-rating">Оценка</label><select id="review-rating" name="rating"><option value="5">5 — отлично</option><option value="4">4 — хорошо</option><option value="3">3 — нормально</option><option value="2">2 — плохо</option><option value="1">1 — очень плохо</option></select></div><div class="field"><label for="review-comment">Комментарий</label><textarea id="review-comment" name="comment" maxlength="500" rows="3"></textarea></div><div id="review-msg" aria-live="polite"></div><button class="btn" type="submit">Отправить отзыв</button></form>' : '');
      const form = document.getElementById('review-form');
      if (form) form.addEventListener('submit', async (e) => { e.preventDefault(); const btn = form.querySelector('button'); const msg = document.getElementById('review-msg'); btn.disabled = true; try { await api.addReview(trip.id, { rating: Number(form.rating.value), comment: form.comment.value.trim() }); trip.hasReviewed = true; if (!stale()) await loadReviews(stale, trip); } catch (err) { msg.innerHTML = errorHtml(err.message, false); btn.disabled = false; } });
    } catch (err) { if (!stale()) box.innerHTML = '<h2>Отзывы о водителе</h2>' + errorHtml(err.message, false); }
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
      '<section aria-labelledby="h-notifications"><h2 id="h-notifications">Уведомления</h2><div id="my-notifications">' + loadingHtml() + '</div></section>' +
      '<section aria-labelledby="h-driver"><h2 id="h-driver">Я водитель</h2><div id="my-trips" aria-live="polite">' + loadingHtml() + '</div></section>' +
      '<section aria-labelledby="h-pass"><h2 id="h-pass">Я пассажир</h2><div id="my-bookings" aria-live="polite">' + loadingHtml() + '</div></section>';
    loadMyTrips(stale); loadMyBookings(stale); loadNotifications(stale);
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

  async function loadNotifications(stale) {
    const box = document.getElementById('my-notifications');
    try {
      const list = await api.notifications();
      if (stale()) return;
      if (!list.length) { box.innerHTML = '<p class="state">Новых уведомлений пока нет.</p>'; return; }
      box.innerHTML = '<ul class="people">' + list.map((n) => '<li>' + (n.read ? '' : '<strong>Новое · </strong>') + esc(n.message) + (n.tripId ? ' · <a href="#/trip/' + esc(n.tripId) + '">Открыть поездку</a>' : '') + (!n.read ? ' <button class="btn btn-secondary" type="button" data-read="' + esc(n.id) + '">Прочитано</button>' : '') + '</li>').join('') + '</ul>';
      box.querySelectorAll('[data-read]').forEach((btn) => btn.addEventListener('click', async () => { btn.disabled = true; try { await api.readNotification(btn.getAttribute('data-read')); if (!stale()) loadNotifications(stale); } catch (err) { if (!stale()) { box.insertAdjacentHTML('afterbegin', errorHtml(err.message, false)); btn.disabled = false; } } }));
    } catch (err) { if (!stale()) box.innerHTML = errorHtml(err.message, true); }
  }

  /* ---------- Экран: профиль (US-10) ---------- */
  async function viewProfile(stale) {
    $app.innerHTML = '<h1 tabindex="-1">Профиль</h1><div id="profile-box">' + loadingHtml('Загружаем профиль…') + '</div>';
    const box = document.getElementById('profile-box');
    try {
      const p = await api.getProfile();
      if (stale()) return;
      box.innerHTML =
        '<form class="card form form-narrow" id="profile-form" novalidate>' +
          '<p class="muted-note">Email: ' + esc(p.email) + '</p>' +
          '<div class="field"><label for="p-name">Имя</label><input id="p-name" name="name" value="' + esc(p.name) + '" maxlength="100" autocomplete="name" required></div>' +
          '<div class="field"><label for="p-contact">Контакт для связи</label><input id="p-contact" name="contact" value="' + esc(p.contact) + '" maxlength="100" autocomplete="off" placeholder="Телефон или @ник в мессенджере">' +
            '<span class="hint">Виден только тем, с кем у вас общая бронь: водителю и его пассажирам</span></div>' +
          '<div class="field"><label for="p-about">О себе</label><textarea id="p-about" name="about" maxlength="300" rows="4">' + esc(p.about) + '</textarea>' +
            '<span class="hint">Видно всем в карточке ваших поездок, до 300 символов</span></div>' +
          '<div id="profile-msg" aria-live="polite"></div>' +
          '<button class="btn" type="submit">Сохранить</button>' +
        '</form>';
      const form = document.getElementById('profile-form');
      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        const msg = document.getElementById('profile-msg'); const btn = form.querySelector('button[type=submit]');
        const d = { name: form.name.value.trim(), contact: form.contact.value.trim(), about: form.about.value.trim() };
        if (!d.name) { msg.innerHTML = '<p class="msg-error" role="alert">Укажите имя.</p>'; return; }
        btn.disabled = true; msg.innerHTML = loadingHtml('Сохраняем…');
        try {
          await api.updateProfile(d);
          if (stale()) return;
          msg.innerHTML = '<p class="msg-ok" role="status">Профиль сохранён.</p>';
        } catch (err) {
          if (stale()) return;
          msg.innerHTML = errorHtml(err.message, false);
        }
        btn.disabled = false;
      });
    } catch (err) {
      if (stale()) return;
      box.innerHTML = errorHtml(err.message, true);
      box.querySelector('[data-retry]').addEventListener('click', () => viewProfile(stale));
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
