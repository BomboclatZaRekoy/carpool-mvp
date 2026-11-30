"""Маршруты, валидация и бизнес-логика серверной части «Поиск попутчиков»."""
import re
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from flask import Flask, g, jsonify, request
from flask_swagger_ui import get_swaggerui_blueprint
from werkzeug.exceptions import HTTPException

from .config import Settings
from .db import Database, from_db, to_db
from .security import Passwords, Tokens
from .openapi import SPEC

MAX_SEATS = 8
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
BODY_ERROR = "Некорректное тело запроса: проверьте JSON и обязательные поля"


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


def trip_id_param(raw: str) -> int:
    if not re.fullmatch(r"[0-9]{1,9}", raw):
        raise bad("Некорректный id")
    return int(raw)


# ---------------- запросы к БД ----------------

TRIP_SELECT = ("SELECT t.id, t.driver_id, u.name AS driver_name, t.from_city, t.to_city, "
               "t.departure_at, t.seats_total, t.price, t.trip_comment, t.status "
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


def lock_trip(tx, trip_id: int):
    """Блокируем строку поездки: одновременные запросы ставятся в очередь (риск R3)."""
    row = tx.one("SELECT * FROM trips WHERE id = ?" + tx.for_update, (trip_id,))
    if row is None:
        raise not_found("Поездка не найдена")
    return row


# ---------------- приложение ----------------

def create_app(settings: Settings) -> Flask:
    app = Flask(__name__)
    # Swagger UI и OpenAPI-схема доступны отдельно от бизнес-маршрутов.
    swagger = get_swaggerui_blueprint(
        "/docs",
        "/openapi.json",
        config={
            "app_name": "Carpool API",
            "persistAuthorization": True,
            "docExpansion": "list",
            "filter": True,
            "displayRequestDuration": True,
        },
    )
    app.register_blueprint(swagger, url_prefix="/docs")

    @app.get("/openapi.json")
    def openapi_spec():
        return jsonify(SPEC)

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
        return jsonify({"status": "ok", "db": ok})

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

    # ---------- поиск (US-3) ----------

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
            booked = booked_map(tx, [r["id"] for r in rows])
            result = [trip_json(r, booked.get(r["id"], 0)) for r in rows]
        return jsonify([t for t in result if t["seatsFree"] > 0])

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
                "b.created_at AS b_created, t.id, t.driver_id, u.name AS driver_name, t.from_city, "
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

    return app
