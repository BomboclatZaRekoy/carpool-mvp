/* Слой работы с сервером. Все запросы к API находятся только в этом файле.
   Интерфейс (app.js) вызывает методы window.api и не знает, реальный это сервер или демо. */
(function () {
  'use strict';

  const cfg = window.APP_CONFIG;
  const SESSION_KEY = 'carpool.session';

  /* ---------- Сессия (токен хранится в localStorage) ---------- */
  const session = {
    read() {
      try { return JSON.parse(localStorage.getItem(SESSION_KEY)) || {}; } catch (e) { return {}; }
    },
    get token() { return this.read().token || null; },
    get name() { return this.read().name || ''; },
    set(data) {
      try { localStorage.setItem(SESSION_KEY, JSON.stringify(data)); } catch (e) { /* хранилище недоступно */ }
    },
    clear() {
      try { localStorage.removeItem(SESSION_KEY); } catch (e) { /* ignore */ }
    },
  };
  window.session = session;

  class ApiError extends Error {
    constructor(status, message) { super(message); this.status = status; }
  }
  window.ApiError = ApiError;

  const DEFAULT_MESSAGES = {
    0: 'Нет связи с сервером. Проверьте, что он запущен и адрес указан верно.',
    401: 'Нужно войти в аккаунт.',
    403: 'Недостаточно прав для этого действия.',
    404: 'Не найдено.',
    409: 'Действие невозможно в текущем состоянии.',
    422: 'Проверьте введённые данные.',
    500: 'Ошибка на сервере. Попробуйте позже.',
  };

  /* ---------- Приведение ответов сервера к единому виду ---------- */
  // Если имена полей в вашем Models.kt отличаются, правится только этот блок.
  function pick(obj, keys) {
    for (const k of keys) if (obj[k] !== undefined && obj[k] !== null) return obj[k];
    return undefined;
  }
  function normalizeTrip(t) {
    if (!t) return null;
    const driver = t.driver && typeof t.driver === 'object' ? t.driver : {};
    return {
      id: pick(t, ['id']),
      fromCity: pick(t, ['fromCity', 'from_city', 'from']),
      toCity: pick(t, ['toCity', 'to_city', 'to']),
      departureAt: pick(t, ['departureAt', 'departure_at', 'departure']),
      seatsTotal: pick(t, ['seatsTotal', 'seats_total']),
      seatsFree: pick(t, ['seatsFree', 'seats_free']),
      price: pick(t, ['price']),
      comment: pick(t, ['comment', 'tripComment', 'trip_comment']),
      status: pick(t, ['status']),
      driverName: pick(t, ['driverName', 'driver_name']) || driver.name,
      driverAbout: pick(t, ['driverAbout', 'driver_about']),
      driverRating: pick(t, ['driverRating', 'driver_rating']),
      driverReviewCount: pick(t, ['driverReviewCount', 'driver_reviews']) || 0,
      // Эти поля сервер присылает только в карточке поездки и только участникам брони (US-10).
      // undefined = поля нет (контакт скрыт), null/'' = участник, но контакт не указан.
      driverContact: t.driverContact,
      isDriver: t.isDriver === true,
      mySeats: pick(t, ['mySeats']),
      hasReviewed: t.hasReviewed === true,
      passengers: Array.isArray(t.passengers)
        ? t.passengers.map((p) => ({ name: p.name, contact: p.contact || '', seats: p.seats }))
        : undefined,
    };
  }
  function normalizeProfile(p) {
    return { name: (p && p.name) || '', email: (p && p.email) || '', contact: (p && p.contact) || '', about: (p && p.about) || '' };
  }
  // Время выезда в фильтре вводят по местному времени, сервер ждёт UTC
  function localToIso(date, hhmm) {
    if (!date || !hhmm) return '';
    const d = new Date(date + 'T' + hhmm);
    return isNaN(d) ? '' : d.toISOString();
  }
  function asList(data, extraKeys) {
    if (Array.isArray(data)) return data;
    if (data && typeof data === 'object') {
      for (const k of (extraKeys || []).concat(['items', 'data', 'trips'])) {
        if (Array.isArray(data[k])) return data[k];
      }
    }
    return [];
  }
  function normalizeBooking(b) {
    const tripId = pick(b, ['tripId', 'trip_id']);
    const trip = b.trip ? normalizeTrip(b.trip) : normalizeTrip(Object.assign({}, b, { id: tripId }));
    if (tripId !== undefined) trip.id = tripId;
    return { tripId: trip.id, seats: pick(b, ['seats']), trip };
  }
  function tripBody(d) {
    const body = {
      fromCity: d.fromCity,
      toCity: d.toCity,
      departureAt: d.departureAt,
      seatsTotal: d.seatsTotal,
    };
    if (d.price !== undefined && d.price !== '') body.price = d.price;
    if (d.comment) body.comment = d.comment;
    return body;
  }
  function userName(data, fallback) {
    return (data && (data.name || (data.user && data.user.name))) || fallback;
  }

  /* ---------- Реальный сервер (fetch) ---------- */
  async function request(method, path, opts) {
    const o = opts || {};
    const useAuth = o.auth !== false;
    const url = new URL(cfg.API_BASE_URL.replace(/\/$/, '') + path);
    if (o.query) {
      Object.keys(o.query).forEach((k) => {
        if (o.query[k] !== '' && o.query[k] != null) url.searchParams.set(k, o.query[k]);
      });
    }
    const headers = {};
    if (o.body !== undefined) headers['Content-Type'] = 'application/json';
    if (useAuth && session.token) headers['Authorization'] = 'Bearer ' + session.token;

    let res;
    try {
      res = await fetch(url, {
        method,
        headers,
        body: o.body !== undefined ? JSON.stringify(o.body) : undefined,
      });
    } catch (e) {
      throw new ApiError(0, DEFAULT_MESSAGES[0]);
    }

    const text = await res.text();
    let data = null;
    if (text) { try { data = JSON.parse(text); } catch (e) { data = text; } }

    if (!res.ok) {
      if (res.status === 401 && useAuth && session.token) {
        // Токен просрочен (живёт 30 минут): сбрасываем сессию и просим войти снова
        session.clear();
        window.dispatchEvent(new Event('session-expired'));
      }
      const message = (data && data.error) || DEFAULT_MESSAGES[res.status] || ('Ошибка ' + res.status);
      throw new ApiError(res.status, message);
    }
    return data;
  }

  const real = {
    health: () => request('GET', '/health', { auth: false }),
    async register(d) {
      await request('POST', '/auth/register', { auth: false, body: { email: d.email, name: d.name, password: d.password } });
    },
    async login(d) {
      const data = await request('POST', '/auth/login', { auth: false, body: { email: d.email, password: d.password } });
      if (!data || !data.token) throw new ApiError(500, 'Сервер не вернул токен.');
      session.set({ token: data.token, name: userName(data, d.email) });
    },
    async searchTrips(q) {
      const query = { from: q.from, to: q.to, date: q.date };
      if (q.sort && q.sort !== 'time') query.sort = q.sort;
      if (q.minSeats) query.minSeats = q.minSeats;
      if (q.maxPrice !== undefined && q.maxPrice !== '') query.maxPrice = q.maxPrice;
      query.departAfter = localToIso(q.date, q.timeFrom);
      query.departBefore = localToIso(q.date, q.timeTo);
      const data = await request('GET', '/trips/search', { query });
      return asList(data).map(normalizeTrip);
    },
    async getProfile() { return normalizeProfile(await request('GET', '/me')); },
    async updateProfile(d) {
      const p = normalizeProfile(await request('PATCH', '/me', { body: { name: d.name, contact: d.contact, about: d.about } }));
      session.set({ token: session.token, name: p.name });
      return p;
    },
    async getTrip(id) { return normalizeTrip(await request('GET', '/trips/' + encodeURIComponent(id))); },
    async createTrip(d) { return normalizeTrip(await request('POST', '/trips', { body: tripBody(d) })); },
    async bookTrip(id, seats) {
      await request('POST', '/trips/' + encodeURIComponent(id) + '/bookings', { body: { seats } });
    },
    async cancelBooking(id) { await request('DELETE', '/trips/' + encodeURIComponent(id) + '/bookings'); },
    async deleteTrip(id) { await request('DELETE', '/trips/' + encodeURIComponent(id)); },
    async myTrips() { return asList(await request('GET', '/me/trips')).map(normalizeTrip); },
    async myBookings() { return asList(await request('GET', '/me/bookings'), ['bookings']).map(normalizeBooking); },
    async getReviews(id) { return asList(await request('GET', '/trips/' + encodeURIComponent(id) + '/reviews')); },
    async addReview(id, d) { return request('POST', '/trips/' + encodeURIComponent(id) + '/reviews', { body: d }); },
    async notifications() { return asList(await request('GET', '/me/notifications')); },
    async readNotification(id) { return request('PATCH', '/me/notifications/' + encodeURIComponent(id) + '/read', { body: {} }); },
  };

  /* ---------- Демо-режим (без сервера, данные в памяти) ---------- */
  const mock = (function () {
    const wait = (ms) => new Promise((r) => setTimeout(r, ms));
    const LATENCY = 600;
    const at = (days, hour) => { const d = new Date(); d.setDate(d.getDate() + days); d.setHours(hour, 0, 0, 0); return d.toISOString(); };
    const localDate = (iso) => { const d = new Date(iso); return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); };

    const users = [
      { id: 1, email: 'demo@example.com', name: 'Демо Пользователь', password: 'Passw0rd123', contact: '', about: '' },
      { id: 2, email: 'anna@example.com', name: 'Анна', password: 'Passw0rd123', contact: '@anna_drive', about: 'Езжу Москва — Тула по будням, не курю, музыка тихо.' },
    ];
    const trips = [
      { id: 1, driverId: 2, fromCity: 'Москва', toCity: 'Тула', departureAt: at(1, 9), seatsTotal: 3, price: 500, comment: 'Без багажа', status: 'ACTIVE' },
      { id: 2, driverId: 2, fromCity: 'Москва', toCity: 'Тула', departureAt: at(1, 18), seatsTotal: 2, price: 450, comment: 'Остановка в Серпухове', status: 'ACTIVE' },
      { id: 3, driverId: 2, fromCity: 'Москва', toCity: 'Калуга', departureAt: at(2, 8), seatsTotal: 4, price: 700, comment: '', status: 'ACTIVE' },
      { id: 4, driverId: 1, fromCity: 'Тула', toCity: 'Москва', departureAt: at(3, 17), seatsTotal: 3, price: null, comment: 'Ваша поездка для примера', status: 'ACTIVE' },
    ];
    const bookings = [];
    const reviews = [];
    const notifications = [];
    let nextNotificationId = 1;
    let nextTripId = 5;

    const me = () => {
      const t = session.token || '';
      const id = Number(t.replace('demo-token-', ''));
      const u = users.find((x) => x.id === id);
      if (!u) throw new ApiError(401, 'Нужно войти в аккаунт.');
      return u;
    };
    const seatsBooked = (tripId) => bookings.filter((b) => b.tripId === tripId).reduce((s, b) => s + b.seats, 0);
    const view = (t) => Object.assign({}, t, {
      seatsFree: t.seatsTotal - seatsBooked(t.id),
      driverName: (users.find((u) => u.id === t.driverId) || {}).name,
      driverAbout: (users.find((u) => u.id === t.driverId) || {}).about || undefined,
      driverRating: (() => { const rs = reviews.filter((r) => r.driverId === t.driverId); return rs.length ? Math.round(rs.reduce((a, r) => a + r.rating, 0) / rs.length * 100) / 100 : null; })(),
      driverReviewCount: reviews.filter((r) => r.driverId === t.driverId).length,
    });
    // Контакты видят только участники брони — те же правила, что на сервере
    const viewFor = (t, u) => {
      const v = view(t);
      v.isDriver = t.driverId === u.id;
      const mine = bookings.find((b) => b.tripId === t.id && b.passengerId === u.id);
      v.mySeats = mine ? mine.seats : undefined;
      if (mine) v.driverContact = (users.find((x) => x.id === t.driverId) || {}).contact || null;
      if (v.isDriver) {
        v.passengers = bookings.filter((b) => b.tripId === t.id).map((b) => {
          const p = users.find((x) => x.id === b.passengerId) || {};
          return { name: p.name, contact: p.contact || '', seats: b.seats };
        });
      }
      return v;
    };
    const findTrip = (id) => {
      const t = trips.find((x) => x.id === Number(id));
      if (!t) throw new ApiError(404, 'Поездка не найдена.');
      return t;
    };

    return {
      async health() { await wait(200); return { status: 'ok (демо)' }; },
      async register(d) {
        await wait(LATENCY);
        const email = String(d.email).trim().toLowerCase();
        if (users.some((u) => u.email === email)) throw new ApiError(409, 'Пользователь с таким email уже существует.');
        if (!d.password || d.password.length < 8) throw new ApiError(422, 'Пароль должен быть не короче 8 символов.');
        users.push({ id: users.length + 1, email, name: d.name, password: d.password, contact: '', about: '' });
      },
      async login(d) {
        await wait(LATENCY);
        const u = users.find((x) => x.email === String(d.email).trim().toLowerCase() && x.password === d.password);
        if (!u) throw new ApiError(401, 'Неверный email или пароль.');
        session.set({ token: 'demo-token-' + u.id, name: u.name });
      },
      async searchTrips(q) {
        await wait(LATENCY); me();
        const norm = (s) => String(s || '').trim().toLowerCase();
        const after = localToIso(q.date, q.timeFrom); const before = localToIso(q.date, q.timeTo);
        let list = trips.map(view).filter((t) =>
          t.status === 'ACTIVE' && norm(t.fromCity) === norm(q.from) && norm(t.toCity) === norm(q.to) &&
          localDate(t.departureAt) === q.date && t.seatsFree > 0 && new Date(t.departureAt) > new Date());
        if (q.minSeats) list = list.filter((t) => t.seatsFree >= Number(q.minSeats));
        if (q.maxPrice !== undefined && q.maxPrice !== '') list = list.filter((t) => t.price != null && t.price <= Number(q.maxPrice));
        if (after) list = list.filter((t) => new Date(t.departureAt) >= new Date(after));
        if (before) list = list.filter((t) => new Date(t.departureAt) <= new Date(before));
        const byTime = (a, b) => new Date(a.departureAt) - new Date(b.departureAt);
        if (q.sort === 'price') list.sort((a, b) => ((a.price == null) - (b.price == null)) || ((a.price || 0) - (b.price || 0)) || byTime(a, b));
        else list.sort(byTime);
        return list;
      },
      async getTrip(id) { await wait(LATENCY); const u = me(); return viewFor(findTrip(id), u); },
      async getProfile() { await wait(LATENCY); return normalizeProfile(me()); },
      async updateProfile(d) {
        await wait(LATENCY); const u = me();
        const name = String(d.name || '').trim();
        if (!name || name.length > 100) throw new ApiError(422, 'Имя: от 1 до 100 символов.');
        if (String(d.contact || '').length > 100) throw new ApiError(422, 'Контакт: не длиннее 100 символов.');
        if (String(d.about || '').length > 300) throw new ApiError(422, 'О себе: не длиннее 300 символов.');
        u.name = name; u.contact = String(d.contact || '').trim(); u.about = String(d.about || '').trim();
        session.set({ token: session.token, name: u.name });
        return normalizeProfile(u);
      },
      async createTrip(d) {
        await wait(LATENCY); const u = me();
        if (new Date(d.departureAt) <= new Date()) throw new ApiError(422, 'Дата отправления должна быть в будущем.');
        const t = { id: nextTripId++, driverId: u.id, fromCity: d.fromCity, toCity: d.toCity, departureAt: d.departureAt,
          seatsTotal: d.seatsTotal, price: d.price === undefined || d.price === '' ? null : d.price, comment: d.comment || '', status: 'ACTIVE' };
        trips.push(t);
        return view(t);
      },
      async bookTrip(id, seats) {
        await wait(LATENCY); const u = me(); const t = findTrip(id);
        if (t.driverId === u.id) throw new ApiError(409, 'Нельзя забронировать место в собственной поездке.');
        if (bookings.some((b) => b.tripId === t.id && b.passengerId === u.id)) throw new ApiError(409, 'Вы уже забронировали место в этой поездке.');
        const free = t.seatsTotal - seatsBooked(t.id);
        if (seats > free) throw new ApiError(409, 'Недостаточно свободных мест: осталось ' + free + '.');
        bookings.push({ tripId: t.id, passengerId: u.id, seats });
        notifications.unshift({ id: nextNotificationId++, userId: t.driverId, tripId: t.id, kind: 'NEW_BOOKING', message: u.name + ' забронировал(а) ' + seats + ' мест(а) в поездке', read: false, createdAt: new Date().toISOString() });
      },
      async cancelBooking(id) {
        await wait(LATENCY); const u = me();
        const i = bookings.findIndex((b) => b.tripId === Number(id) && b.passengerId === u.id);
        if (i < 0) throw new ApiError(404, 'Бронь не найдена.');
        bookings.splice(i, 1);
      },
      async deleteTrip(id) {
        await wait(LATENCY); const u = me(); const t = findTrip(id);
        if (t.driverId !== u.id) throw new ApiError(403, 'Менять поездку может только водитель.');
        trips.splice(trips.indexOf(t), 1);
        for (let i = bookings.length - 1; i >= 0; i--) if (bookings[i].tripId === t.id) bookings.splice(i, 1);
      },
      async myTrips() { await wait(LATENCY); const u = me(); return trips.filter((t) => t.driverId === u.id).map(view); },
      async myBookings() {
        await wait(LATENCY); const u = me();
        return bookings.filter((b) => b.passengerId === u.id).map((b) => ({ tripId: b.tripId, seats: b.seats, trip: view(findTrip(b.tripId)) }));
      },
      async getReviews(id) { await wait(LATENCY); return reviews.filter((r) => r.tripId === Number(id)).map((r) => Object.assign({}, r)); },
      async addReview(id, d) {
        await wait(LATENCY); const u = me(); const t = findTrip(id);
        if (t.driverId === u.id || !bookings.some((b) => b.tripId === t.id && b.passengerId === u.id)) throw new ApiError(403, 'Отзыв доступен только пассажиру с бронью.');
        if (new Date(t.departureAt) > new Date()) throw new ApiError(409, 'Отзыв можно оставить после времени поездки.');
        if (reviews.some((r) => r.tripId === t.id && r.passengerId === u.id)) throw new ApiError(409, 'Вы уже оставили отзыв.');
        if (!Number.isInteger(Number(d.rating)) || Number(d.rating) < 1 || Number(d.rating) > 5) throw new ApiError(422, 'Оценка должна быть от 1 до 5.');
        const r = { id: reviews.length + 1, tripId: t.id, passengerId: u.id, driverId: t.driverId, rating: Number(d.rating), comment: String(d.comment || '').trim(), passengerName: u.name, createdAt: new Date().toISOString() };
        reviews.push(r); notifications.unshift({ id: nextNotificationId++, userId: t.driverId, tripId: t.id, kind: 'NEW_REVIEW', message: u.name + ' оставил(а) отзыв о вашей поездке', read: false, createdAt: r.createdAt }); return r;
      },
      async notifications() { await wait(LATENCY); const u = me(); return notifications.filter((n) => n.userId === u.id).map((n) => Object.assign({}, n)); },
      async readNotification(id) { await wait(LATENCY); const u = me(); const n = notifications.find((x) => x.id === Number(id) && x.userId === u.id); if (!n) throw new ApiError(404, 'Уведомление не найдено.'); n.read = true; },
    };
  })();

  window.api = cfg.DEMO_MODE ? mock : real;
})();
