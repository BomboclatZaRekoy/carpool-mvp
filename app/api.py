"""Маршруты, валидация и бизнес-логика серверной части «Поиск попутчиков»."""
import re
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from pathlib import Path

from flask import Flask, g, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException

from .config import Settings
from .db import Database, from_db, to_db
from .security import Passwords, Tokens

MAX_SEATS = 8
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
BODY_ERROR = "Некорректное тело запроса: проверьте JSON и обязательные поля"
SORTS = ("time", "price")
MAX_PRICE = 100_000


class ApiError(Exception):
    """Ошибка бизнес-логики или валидации: превращается в JSON {"error": "..."} с нужным кодом."""

    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status
        self.msg = msg


def bad(msg):      return ApiError(422, msg)
def conflict(msg): return ApiError(409, msg)
def not_found(msg="Не найдено"): return ApiError(404, msg)


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------- разбор тела запроса ----------------

def json_body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise bad(BODY_ERROR)
    return data


def str_field(d, key, required=True):
    v = d.get(key)
    if v is None:
        if required:
            raise bad(BODY_ERROR)
        return None
    if not isinstance(v, str):
        raise bad(BODY_ERROR)
    return v


def int_field(d, key, required=True, default=None):
    v = d.get(key)
    if v is None:
        if default is not None:
            return default
        if required:
            raise bad(BODY_ERROR)
        return None
    if isinstance(v, bool) or not isinstance(v, int):
        raise bad(BODY_ERROR)
    return v


def city(value: str, field: str) -> str:
    t = value.strip()
    if not t or len(t) > 100:
        raise bad(f"{field}: от 1 до 100 символов")
    return t


def parse_departure(value: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value.strip())
        if dt.tzinfo is None:
            raise ValueError
    except ValueError:
        raise bad("Дата и время в формате UTC, например 2026-12-20T09:30:00Z")
    return dt.astimezone(timezone.utc).replace(microsecond=0)


def check_price(price):
    if price is not None and not 0 <= price <= 100_000:
        raise bad("Цена: от 0 до 100000")


def check_comment(comment):
    if comment is not None and len(comment) > 500:
        raise bad("Комментарий: не длиннее 500 символов")


def optional_text(value, label, max_len):
    """Необязательное текстовое поле профиля: пустая строка означает «очистить»."""
    if value is None:
        return None
    t = value.strip()
    if len(t) > max_len:
        raise bad(f"{label}: не длиннее {max_len} символов")
    return t


def query_int(name: str, label: str, low: int, high: int):
    """Необязательный целый параметр строки запроса."""
    raw = request.args.get(name, "").strip()
    if not raw:
        return None
    if not re.fullmatch(r"[0-9]{1,9}", raw) or not low <= int(raw) <= high:
        raise bad(f"{label}: целое число от {low} до {high}")
    return int(raw)


def query_time(name: str):
    """Необязательная граница времени выезда: дата и время с поясом, например ...T09:30:00Z."""
    raw = request.args.get(name, "").strip()
    if not raw:
        return None
    try:
        return parse_departure(raw)
    except ApiError:
        raise bad(f"{name}: дата и время в формате UTC, например 2026-12-20T09:30:00Z")


def trip_id_param(raw: str) -> int:
    if not re.fullmatch(r"[0-9]{1,9}", raw):
        raise bad("Некорректный id")
    return int(raw)


# ---------------- запросы к БД ----------------

TRIP_SELECT = ("SELECT t.id, t.driver_id, u.name AS driver_name, t.from_city, t.to_city, "
               "t.departure_at, t.seats_total, t.price, t.trip_comment, t.status, "
               "u.about AS driver_about, "
               "(SELECT AVG(r.rating) FROM reviews r WHERE r.driver_id = t.driver_id) AS driver_rating, "
               "(SELECT COUNT(*) FROM reviews r WHERE r.driver_id = t.driver_id) AS driver_reviews "
               "FROM trips t JOIN users u ON u.id = t.driver_id ")


def booked_seats(tx, trip_id: int) -> int:
    row = tx.one("SELECT COALESCE(SUM(seats), 0) AS n FROM bookings WHERE trip_id = ?", (trip_id,))
    return int(row["n"])


def booked_map(tx, trip_ids) -> dict:
    """Занятые места сразу по нескольким поездкам: {id поездки: занято мест}."""
    if not trip_ids:
        return {}
    marks = ",".join("?" * len(trip_ids))
    rows = tx.all(f"SELECT trip_id, SUM(seats) AS n FROM bookings WHERE trip_id IN ({marks}) "
                  "GROUP BY trip_id", tuple(trip_ids))
    return {r["trip_id"]: int(r["n"]) for r in rows}


def trip_json(row, booked: int) -> dict:
    return {
        "id": row["id"],
        "driverId": row["driver_id"],
        "driverName": row["driver_name"],
        "driverAbout": row.get("driver_about"),
        "driverRating": round(float(row["driver_rating"]), 2) if row.get("driver_rating") is not None else None,
        "driverReviewCount": int(row.get("driver_reviews") or 0),
        "fromCity": row["from_city"],
        "toCity": row["to_city"],
        "departureAt": iso(from_db(row["departure_at"])),
        "seatsTotal": row["seats_total"],
        "seatsFree": row["seats_total"] - booked,
        "price": row["price"],
        "comment": row["trip_comment"],
        "status": row["status"],
    }


def booking_json(row) -> dict:
    return {
        "id": row["id"],
        "tripId": row["trip_id"],
        "passengerId": row["passenger_id"],
        "seats": row["seats"],
        "createdAt": iso(from_db(row["created_at"])),
    }


def load_trip(tx, trip_id: int):
    row = tx.one(TRIP_SELECT + "WHERE t.id = ?", (trip_id,))
    return trip_json(row, booked_seats(tx, trip_id)) if row else None


def with_participant_data(tx, trip: dict, user_id: int) -> dict:
    """Дополняет карточку данными, которые зависят от того, кто смотрит (NFR-3).

    Контакт водителя получает только пассажир с бронью, контакты пассажиров — только
    водитель этой поездки. Остальные пользователи контактов не видят.
    """
    trip["isDriver"] = trip["driverId"] == user_id
    mine = tx.one("SELECT seats FROM bookings WHERE trip_id = ? AND passenger_id = ?",
                  (trip["id"], user_id))
    trip["mySeats"] = mine["seats"] if mine else None
    trip["hasReviewed"] = bool(tx.one("SELECT id FROM reviews WHERE trip_id = ? AND passenger_id = ?", (trip["id"], user_id)))
    if mine:
        driver = tx.one("SELECT contact FROM users WHERE id = ?", (trip["driverId"],))
        trip["driverContact"] = driver["contact"]
    if trip["isDriver"]:
        rows = tx.all("SELECT u.name, u.contact, b.seats FROM bookings b "
                      "JOIN users u ON u.id = b.passenger_id WHERE b.trip_id = ? "
                      "ORDER BY b.created_at, b.id", (trip["id"],))
        trip["passengers"] = [{"name": r["name"], "contact": r["contact"], "seats": r["seats"]}
                              for r in rows]
    return trip


def lock_trip(tx, trip_id: int):
    """Блокируем строку поездки: одновременные запросы ставятся в очередь (риск R3)."""
    row = tx.one("SELECT * FROM trips WHERE id = ?" + tx.for_update, (trip_id,))
    if row is None:
        raise not_found("Поездка не найдена")
    return row


# ---------------- приложение ----------------

def create_app(settings: Settings) -> Flask:
    frontend_dir = Path(__file__).resolve().parent.parent / "docs" / "app"
    app = Flask(__name__, static_folder=str(frontend_dir), static_url_path="")
    
    @app.get("/")
    def frontend_index():
        return send_from_directory(app.static_folder, "index.html")
    app.json.ensure_ascii = False   # кириллица в ответах читаема
    app.json.sort_keys = False      # порядок полей как в описании API
    db = Database(settings)
    tokens = Tokens(settings.jwt_secret)
    origins = {o.rstrip("/") for o in settings.cors_origins}

    def error(status, msg):
        resp = jsonify({"error": msg})
        resp.status_code = status
        return resp

    # ---- CORS: браузер разрешает веб-клиенту обращаться к API только с перечисленных адресов ----
    @app.before_request
    def cors_preflight():
        if request.method == "OPTIONS" and "Access-Control-Request-Method" in request.headers:
            if request.headers.get("Origin", "").rstrip("/") not in origins:
                return error(403, "Этот адрес не разрешён (CORS)")
            resp = app.make_response(("", 204))
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
            resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
            resp.headers["Access-Control-Max-Age"] = "600"
            return resp

    @app.after_request
    def cors_headers(resp):
        origin = request.headers.get("Origin", "")
        if origin and origin.rstrip("/") in origins:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
        return resp

    # ---- ошибки ----
    @app.errorhandler(ApiError)
    def on_api_error(e):
        return error(e.status, e.msg)

    @app.errorhandler(HTTPException)
    def on_http_error(e):
        msg = {404: "Не найдено", 405: "Метод не поддерживается"}.get(e.code, e.name)
        return error(e.code, msg)

    @app.errorhandler(Exception)
    def on_unexpected(e):
        app.logger.exception("Необработанная ошибка")
        return error(500, "Внутренняя ошибка сервера")

    # ---- вход по токену ----
    def login_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            header = request.headers.get("Authorization", "")
            uid = None
            if header.startswith("Bearer "):
                uid = tokens.user_id(header[7:].strip())
            if uid is not None:
                with db.transaction() as tx:
                    if tx.one("SELECT id FROM users WHERE id = ?", (uid,)) is None:
                        uid = None
            if uid is None:
                raise ApiError(401, "Требуется вход: токен отсутствует или недействителен")
            g.user_id = uid
            return fn(*args, **kwargs)
        return wrapper

    # ---------- открытые адреса ----------

    @app.get("/health")
    def health():
        try:
            with db.transaction() as tx:
                tx.one("SELECT id FROM users LIMIT 1")
            ok = "ok"
        except Exception:
            ok = "error"
        response = jsonify({"status": "ok" if ok == "ok" else "error", "db": ok})
        if ok != "ok":
            response.status_code = 503
        return response

    @app.post("/auth/register")
    def register():
        d = json_body()
        email = str_field(d, "email").strip().lower()
        name = str_field(d, "name").strip()
        password = str_field(d, "password")
        if len(email) > 255 or not EMAIL_RE.match(email):
            raise bad("Некорректный email")
        if not name or len(name) > 100:
            raise bad("Имя: от 1 до 100 символов")
        if not 8 <= len(password) <= 128:
            raise bad("Пароль: от 8 до 128 символов")
        pwd_hash = Passwords.hash(password)
        with db.transaction() as tx:
            if tx.one("SELECT id FROM users WHERE email = ?", (email,)):
                raise conflict("Пользователь с таким email уже существует")
            row = tx.one("INSERT INTO users (email, name, password_hash, created_at) "
                         "VALUES (?, ?, ?, ?) RETURNING id", (email, name, pwd_hash, to_db(now())))
        return jsonify({"id": row["id"], "email": email, "name": name}), 201

    @app.post("/auth/login")
    def login():
        d = json_body()
        email = str_field(d, "email").strip().lower()
        password = str_field(d, "password")
        with db.transaction() as tx:
            row = tx.one("SELECT id, password_hash FROM users WHERE email = ?", (email,))
        if row is None:
            Passwords.verify(password, Passwords.dummy_hash())  # выравниваем время ответа
            ok = False
        else:
            ok = Passwords.verify(password, row["password_hash"])
        if row is None or not ok:
            raise ApiError(401, "Неверный email или пароль")
        return jsonify({"token": tokens.create(row["id"])})

    # ---------- поиск (US-3) и фильтры с сортировкой (US-9) ----------

    @app.get("/trips/search")
    @login_required
    def search():
        frm = request.args.get("from", "").strip()
        to = request.args.get("to", "").strip()
        date_s = request.args.get("date", "").strip()
        if not frm or not to or not date_s:
            raise bad("Нужны параметры from, to и date (YYYY-MM-DD)")
        try:
            if not DATE_RE.match(date_s):
                raise ValueError
            day = date.fromisoformat(date_s)
        except ValueError:
            raise bad("Дата в формате YYYY-MM-DD")
        # необязательные фильтры и сортировка
        min_seats = query_int("minSeats", "minSeats", 1, MAX_SEATS)
        max_price = query_int("maxPrice", "maxPrice", 0, MAX_PRICE)
        depart_after = query_time("departAfter")
        depart_before = query_time("departBefore")
        if depart_after and depart_before and depart_after > depart_before:
            raise bad("departAfter не может быть позже departBefore")
        sort = request.args.get("sort", "time").strip() or "time"
        if sort not in SORTS:
            raise bad("sort: time (по времени) или price (по цене)")

        day_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        day_end = day_start + timedelta(days=1)
        with db.transaction() as tx:
            rows = tx.all(TRIP_SELECT + "WHERE t.status = 'ACTIVE' AND t.departure_at >= ? "
                          "AND t.departure_at < ? AND t.departure_at > ? ORDER BY t.departure_at",
                          (to_db(day_start), to_db(day_end), to_db(now())))
            # города сравниваем без учёта регистра в Python: одинаково для любых СУБД и локалей
            rows = [r for r in rows
                    if r["from_city"].casefold() == frm.casefold()
                    and r["to_city"].casefold() == to.casefold()]
            if depart_after:
                rows = [r for r in rows if from_db(r["departure_at"]) >= depart_after]
            if depart_before:
                rows = [r for r in rows if from_db(r["departure_at"]) <= depart_before]
            booked = booked_map(tx, [r["id"] for r in rows])
            result = [trip_json(r, booked.get(r["id"], 0)) for r in rows]
        result = [t for t in result if t["seatsFree"] > 0]
        if min_seats is not None:
            result = [t for t in result if t["seatsFree"] >= min_seats]
        if max_price is not None:
            # поездка без указанной цены под фильтр «цена до» не подходит: цена неизвестна
            result = [t for t in result if t["price"] is not None and t["price"] <= max_price]
        if sort == "price":
            # сначала дешёвые, поездки без цены в конце; при равной цене раньше та, что раньше выезжает
            result.sort(key=lambda t: (t["price"] is None, t["price"] or 0, t["departureAt"]))
        return jsonify(result)

    # ---------- профиль (US-10) ----------

    def profile_json(row) -> dict:
        return {"id": row["id"], "email": row["email"], "name": row["name"],
                "contact": row["contact"], "about": row["about"]}

    @app.get("/me")
    @login_required
    def get_profile():
        with db.transaction() as tx:
            row = tx.one("SELECT id, email, name, contact, about FROM users WHERE id = ?", (g.user_id,))
        return jsonify(profile_json(row))

    @app.patch("/me")
    @login_required
    def update_profile():
        d = json_body()
        f_name = str_field(d, "name", required=False)
        f_contact = str_field(d, "contact", required=False)
        f_about = str_field(d, "about", required=False)
        if f_name is None and f_contact is None and f_about is None:
            raise bad("Нет данных для изменения")
        with db.transaction() as tx:
            row = tx.one("SELECT id, email, name, contact, about FROM users WHERE id = ?", (g.user_id,))
            name = row["name"]
            if f_name is not None:
                name = f_name.strip()
                if not name or len(name) > 100:
                    raise bad("Имя: от 1 до 100 символов")
            contact, about = row["contact"], row["about"]
            if f_contact is not None:
                contact = optional_text(f_contact, "Контакт", 100) or None   # пустая строка очищает поле
            if f_about is not None:
                about = optional_text(f_about, "О себе", 300) or None
            tx.run("UPDATE users SET name = ?, contact = ?, about = ? WHERE id = ?",
                   (name, contact, about, g.user_id))
            row = tx.one("SELECT id, email, name, contact, about FROM users WHERE id = ?", (g.user_id,))
        return jsonify(profile_json(row))

    # ---------- мои поездки и брони (US-6) ----------

    @app.get("/me/trips")
    @login_required
    def my_trips():
        with db.transaction() as tx:
            rows = tx.all(TRIP_SELECT + "WHERE t.driver_id = ? ORDER BY t.departure_at", (g.user_id,))
            booked = booked_map(tx, [r["id"] for r in rows])
            return jsonify([trip_json(r, booked.get(r["id"], 0)) for r in rows])

    @app.get("/me/bookings")
    @login_required
    def my_bookings():
        with db.transaction() as tx:
            rows = tx.all(
                "SELECT b.id AS b_id, b.trip_id, b.passenger_id, b.seats AS b_seats, "
                "b.created_at AS b_created, t.id, t.driver_id, u.name AS driver_name, "
                "u.about AS driver_about, t.from_city, "
                "t.to_city, t.departure_at, t.seats_total, t.price, t.trip_comment, t.status "
                "FROM bookings b JOIN trips t ON t.id = b.trip_id JOIN users u ON u.id = t.driver_id "
                "WHERE b.passenger_id = ? ORDER BY t.departure_at", (g.user_id,))
            booked = booked_map(tx, [r["id"] for r in rows])
            result = [{
                "booking": booking_json({"id": r["b_id"], "trip_id": r["trip_id"],
                                         "passenger_id": r["passenger_id"], "seats": r["b_seats"],
                                         "created_at": r["b_created"]}),
                "trip": trip_json(r, booked.get(r["id"], 0)),
            } for r in rows]
        return jsonify(result)

    # ---------- поездки: создание, чтение, изменение, удаление (US-2, US-4, US-7) ----------

    @app.post("/trips")
    @login_required
    def create_trip():
        d = json_body()
        frm = city(str_field(d, "fromCity"), "Откуда")
        to = city(str_field(d, "toCity"), "Куда")
        departure_raw = str_field(d, "departureAt")
        seats = int_field(d, "seatsTotal")
        price = int_field(d, "price", required=False)
        comment = str_field(d, "comment", required=False)
        if comment is not None:
            comment = comment.strip()
        if frm.casefold() == to.casefold():
            raise bad("Пункты отправления и прибытия не должны совпадать")
        departure = parse_departure(departure_raw)
        if departure <= now():
            raise bad("Время отправления должно быть в будущем")
        if not 1 <= seats <= MAX_SEATS:
            raise bad(f"Число мест: от 1 до {MAX_SEATS}")
        check_price(price)
        check_comment(comment)
        with db.transaction() as tx:
            row = tx.one("INSERT INTO trips (driver_id, from_city, to_city, departure_at, seats_total, "
                         "price, trip_comment, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?) "
                         "RETURNING id", (g.user_id, frm, to, to_db(departure), seats, price, comment,
                                          to_db(now())))
            trip = load_trip(tx, row["id"])
        return jsonify(trip), 201

    @app.get("/trips/<raw_id>")
    @login_required
    def get_trip(raw_id):
        trip_id = trip_id_param(raw_id)
        with db.transaction() as tx:
            trip = load_trip(tx, trip_id)
            if trip is not None:
                trip = with_participant_data(tx, trip, g.user_id)
        if trip is None:
            raise not_found("Поездка не найдена")
        return jsonify(trip)

    @app.patch("/trips/<raw_id>")
    @login_required
    def update_trip(raw_id):
        trip_id = trip_id_param(raw_id)
        d = json_body()
        f_from = str_field(d, "fromCity", required=False)
        f_to = str_field(d, "toCity", required=False)
        f_dep = str_field(d, "departureAt", required=False)
        f_seats = int_field(d, "seatsTotal", required=False)
        f_price = int_field(d, "price", required=False)
        f_comment = str_field(d, "comment", required=False)
        f_status = str_field(d, "status", required=False)
        if all(v is None for v in (f_from, f_to, f_dep, f_seats, f_price, f_comment, f_status)):
            raise bad("Нет данных для изменения")
        with db.transaction() as tx:
            row = lock_trip(tx, trip_id)
            if row["driver_id"] != g.user_id:
                raise ApiError(403, "Менять поездку может только её водитель")
            new_from = city(f_from, "Откуда") if f_from is not None else row["from_city"]
            new_to = city(f_to, "Куда") if f_to is not None else row["to_city"]
            if new_from.casefold() == new_to.casefold():
                raise bad("Пункты отправления и прибытия не должны совпадать")
            new_dep = parse_departure(f_dep) if f_dep is not None else None
            if new_dep is not None and new_dep <= now():
                raise bad("Время отправления должно быть в будущем")
            new_seats = f_seats if f_seats is not None else row["seats_total"]
            if not 1 <= new_seats <= MAX_SEATS:
                raise bad(f"Число мест: от 1 до {MAX_SEATS}")
            booked = booked_seats(tx, trip_id)
            if new_seats < booked:
                raise conflict(f"Нельзя поставить мест меньше, чем уже забронировано ({booked})")
            check_price(f_price)
            new_comment = f_comment.strip() if f_comment is not None else None
            check_comment(new_comment)
            if f_status is not None and f_status not in ("ACTIVE", "CANCELLED"):
                raise bad("Статус: ACTIVE или CANCELLED")
            tx.run("UPDATE trips SET from_city = ?, to_city = ?, departure_at = ?, seats_total = ?, "
                   "price = ?, trip_comment = ?, status = ? WHERE id = ?",
                   (new_from, new_to,
                    to_db(new_dep) if new_dep is not None else row["departure_at"],
                    new_seats,
                    f_price if f_price is not None else row["price"],
                    new_comment if new_comment is not None else row["trip_comment"],
                    f_status if f_status is not None else row["status"],
                    trip_id))
            trip = load_trip(tx, trip_id)
        return jsonify(trip)

    @app.delete("/trips/<raw_id>")
    @login_required
    def delete_trip(raw_id):
        trip_id = trip_id_param(raw_id)
        with db.transaction() as tx:
            row = lock_trip(tx, trip_id)
            if row["driver_id"] != g.user_id:
                raise ApiError(403, "Удалять поездку может только её водитель")
            tx.run("DELETE FROM trips WHERE id = ?", (trip_id,))  # брони удаляются каскадно
        return "", 204

    # ---------- бронирование (US-5, US-8) ----------

    @app.post("/trips/<raw_id>/bookings")
    @login_required
    def book(raw_id):
        trip_id = trip_id_param(raw_id)
        d = json_body()
        seats = int_field(d, "seats", default=1)
        if not 1 <= seats <= MAX_SEATS:
            raise bad(f"Число мест: от 1 до {MAX_SEATS}")
        with db.transaction() as tx:
            trip = lock_trip(tx, trip_id)
            if trip["status"] != "ACTIVE":
                raise conflict("Поездка отменена")
            if trip["driver_id"] == g.user_id:
                raise conflict("Нельзя бронировать место в собственной поездке")
            if from_db(trip["departure_at"]) <= now():
                raise conflict("Поездка уже началась")
            if tx.one("SELECT id FROM bookings WHERE trip_id = ? AND passenger_id = ?",
                      (trip_id, g.user_id)):
                raise conflict("Вы уже забронировали место в этой поездке")
            free = trip["seats_total"] - booked_seats(tx, trip_id)
            if seats > free:
                raise conflict(f"Недостаточно свободных мест: осталось {free}")
            saved = tx.one("INSERT INTO bookings (trip_id, passenger_id, seats, created_at) "
                           "VALUES (?, ?, ?, ?) RETURNING id, trip_id, passenger_id, seats, created_at",
                           (trip_id, g.user_id, seats, to_db(now())))
            passenger = tx.one("SELECT name FROM users WHERE id = ?", (g.user_id,))
            tx.run("INSERT INTO notifications (user_id, trip_id, kind, message, created_at) "
                   "VALUES (?, ?, 'NEW_BOOKING', ?, ?)",
                   (trip["driver_id"], trip_id,
                    f"{passenger['name']} забронировал(а) {seats} мест(а) в поездке", to_db(now())))
        return jsonify(booking_json(saved)), 201

    @app.delete("/trips/<raw_id>/bookings")
    @login_required
    def cancel_booking(raw_id):
        trip_id = trip_id_param(raw_id)
        with db.transaction() as tx:
            trip = lock_trip(tx, trip_id)
            if from_db(trip["departure_at"]) <= now():
                raise conflict("Поездка уже началась")
            removed = tx.run("DELETE FROM bookings WHERE trip_id = ? AND passenger_id = ?",
                             (trip_id, g.user_id))
            if removed == 0:
                raise not_found("У вас нет брони на эту поездку")
        return "", 204


    # ---------- отзывы и рейтинг водителей (US-11) ----------

    @app.get("/trips/<raw_id>/reviews")
    @login_required
    def trip_reviews(raw_id):
        trip_id = trip_id_param(raw_id)
        with db.transaction() as tx:
            if tx.one("SELECT id FROM trips WHERE id = ?", (trip_id,)) is None:
                raise not_found("Поездка не найдена")
            rows = tx.all("SELECT r.id, r.trip_id, r.rating, r.comment, r.created_at, "
                          "u.name AS passenger_name FROM reviews r JOIN users u ON u.id = r.passenger_id "
                          "WHERE r.trip_id = ? ORDER BY r.created_at DESC, r.id DESC", (trip_id,))
        return jsonify([{"id": r["id"], "tripId": r["trip_id"], "rating": r["rating"],
                         "comment": r["comment"], "passengerName": r["passenger_name"],
                         "createdAt": iso(from_db(r["created_at"]))} for r in rows])

    @app.post("/trips/<raw_id>/reviews")
    @login_required
    def create_review(raw_id):
        trip_id = trip_id_param(raw_id)
        d = json_body()
        rating = int_field(d, "rating")
        comment = str_field(d, "comment", required=False)
        if rating is None or not 1 <= rating <= 5:
            raise bad("Оценка должна быть целым числом от 1 до 5")
        comment = optional_text(comment, "Комментарий", 500) if comment is not None else None
        with db.transaction() as tx:
            trip = tx.one("SELECT id, driver_id, departure_at FROM trips WHERE id = ?", (trip_id,))
            if trip is None:
                raise not_found("Поездка не найдена")
            if trip["driver_id"] == g.user_id:
                raise conflict("Нельзя оставить отзыв о собственной поездке")
            if tx.one("SELECT id FROM bookings WHERE trip_id = ? AND passenger_id = ?", (trip_id, g.user_id)) is None:
                raise ApiError(403, "Оставить отзыв могут только пассажиры этой поездки")
            if from_db(trip["departure_at"]) > now():
                raise conflict("Отзыв можно оставить после времени поездки")
            if tx.one("SELECT id FROM reviews WHERE trip_id = ? AND passenger_id = ?", (trip_id, g.user_id)):
                raise conflict("Вы уже оставили отзыв об этой поездке")
            row = tx.one("INSERT INTO reviews (trip_id, passenger_id, driver_id, rating, comment, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?) RETURNING id, trip_id, rating, comment, created_at",
                         (trip_id, g.user_id, trip["driver_id"], rating, comment, to_db(now())))
            passenger = tx.one("SELECT name FROM users WHERE id = ?", (g.user_id,))
            tx.run("INSERT INTO notifications (user_id, trip_id, kind, message, created_at) "
                   "VALUES (?, ?, 'NEW_REVIEW', ?, ?)",
                   (trip["driver_id"], trip_id, f"{passenger['name']} оставил(а) отзыв о вашей поездке", to_db(now())))
        return jsonify({"id": row["id"], "tripId": row["trip_id"], "rating": row["rating"],
                        "comment": row["comment"], "createdAt": iso(from_db(row["created_at"]))}), 201

    # ---------- уведомления в интерфейсе (US-12) ----------

    @app.get("/me/notifications")
    @login_required
    def my_notifications():
        with db.transaction() as tx:
            rows = tx.all("SELECT id, trip_id, kind, message, created_at, read_at FROM notifications "
                          "WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT 100", (g.user_id,))
        return jsonify([{"id": r["id"], "tripId": r["trip_id"], "kind": r["kind"],
                         "message": r["message"], "createdAt": iso(from_db(r["created_at"])),
                         "read": r["read_at"] is not None} for r in rows])

    @app.patch("/me/notifications/<raw_id>/read")
    @login_required
    def read_notification(raw_id):
        notification_id = trip_id_param(raw_id)
        with db.transaction() as tx:
            changed = tx.run("UPDATE notifications SET read_at = ? WHERE id = ? AND user_id = ?",
                             (to_db(now()), notification_id, g.user_id))
            if not changed:
                raise not_found("Уведомление не найдено")
        return jsonify({"id": notification_id, "read": True})

    return app
