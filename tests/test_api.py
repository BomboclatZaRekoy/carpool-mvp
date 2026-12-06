"""Автотесты API: Flask test client, база SQLite в памяти (Docker и PostgreSQL не нужны)."""
import unittest
from datetime import datetime, timedelta, timezone

from app.api import create_app
from app.config import Settings
from app.security import Passwords

SECRET = "test-secret-test-secret-test-secret-123456"
ORIGIN = "http://localhost:5500"


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app(Settings(jwt_secret=SECRET, db_url="sqlite:///:memory:"))
        self.client = self.app.test_client()
        self.departure_dt = datetime.now(timezone.utc) + timedelta(days=3)
        self.departure = iso(self.departure_dt)
        self.departure_date = self.departure[:10]

    # ---------- помощники ----------
    def sign_up(self, email):
        r = self.client.post("/auth/register", json={"email": email, "name": "User " + email,
                                                      "password": "password123"})
        self.assertEqual(201, r.status_code)
        r = self.client.post("/auth/login", json={"email": email, "password": "password123"})
        self.assertEqual(200, r.status_code)
        return r.get_json()["token"]

    @staticmethod
    def auth(token):
        return {"Authorization": "Bearer " + token}

    def new_trip(self, token, frm="Москва", to="Тула", seats=3, at=None, price=500):
        body = {"fromCity": frm, "toCity": to, "departureAt": at or self.departure,
                "seatsTotal": seats}
        if price is not None:
            body["price"] = price
        return self.client.post("/trips", headers=self.auth(token), json=body)

    def search(self, token, **params):
        query = {"from": "Москва", "to": "Тула", "date": self.departure_date}
        query.update(params)
        return self.client.get("/trips/search", query_string=query, headers=self.auth(token))

    def at(self, hhmm):
        """Время выезда в день поиска (UTC), например at("08:00")."""
        return f"{self.departure_date}T{hhmm}:00Z"

    def book(self, token, trip_id, seats=1):
        return self.client.post(f"/trips/{trip_id}/bookings", headers=self.auth(token),
                                json={"seats": seats})

    # ---------- состояние сервера ----------
    def test_health_returns_ok(self):
        r = self.client.get("/health")
        self.assertEqual(200, r.status_code)
        self.assertEqual("ok", r.get_json()["db"])

    # ---------- регистрация и вход (4) ----------
    def test_register_and_login_return_token(self):
        token = self.sign_up("a@example.com")
        self.assertEqual(3, len(token.split(".")))

    def test_duplicate_email_is_rejected(self):
        self.sign_up("dup@example.com")
        again = self.client.post("/auth/register", json={"email": "DUP@example.com", "name": "X",
                                                          "password": "password123"})
        self.assertEqual(409, again.status_code)

    def test_wrong_password_and_unknown_user_give_same_answer(self):
        self.sign_up("who@example.com")
        wrong = self.client.post("/auth/login", json={"email": "who@example.com", "password": "bad-password"})
        unknown = self.client.post("/auth/login", json={"email": "nobody@example.com", "password": "password123"})
        self.assertEqual(401, wrong.status_code)
        self.assertEqual(401, unknown.status_code)
        self.assertEqual(wrong.get_data(as_text=True), unknown.get_data(as_text=True))

    def test_password_is_stored_as_salted_hash(self):
        a = Passwords.hash("password123")
        b = Passwords.hash("password123")
        self.assertNotEqual(a, b)
        self.assertTrue(Passwords.verify("password123", a))
        self.assertFalse(Passwords.verify("other-password", a))
        self.assertNotIn("password123", a)

    # ---------- доступ ----------
    def test_trips_require_token(self):
        self.assertEqual(401, self.client.get("/me/trips").status_code)
        self.assertEqual(401, self.client.get("/trips/search?from=a&to=b&date=2030-01-01").status_code)

    # ---------- создание поездки (3) ----------
    def test_create_trip_sets_free_seats_equal_to_total(self):
        driver = self.sign_up("driver@example.com")
        r = self.new_trip(driver, seats=4)
        self.assertEqual(201, r.status_code)
        self.assertEqual(4, r.get_json()["seatsFree"])

    def test_trip_in_the_past_is_rejected(self):
        driver = self.sign_up("past@example.com")
        past = iso(datetime.now(timezone.utc) - timedelta(days=1))
        self.assertEqual(422, self.new_trip(driver, at=past).status_code)

    def test_invalid_body_gives_422(self):
        driver = self.sign_up("bad@example.com")
        r = self.client.post("/trips", headers=self.auth(driver), json={"fromCity": "Москва"})
        self.assertEqual(422, r.status_code)

    # ---------- поиск ----------
    def test_search_finds_trip_by_route_ignoring_case_and_skips_others(self):
        driver = self.sign_up("s-driver@example.com")
        passenger = self.sign_up("s-pass@example.com")
        self.new_trip(driver, frm="Москва", to="Тула")
        self.new_trip(driver, frm="Москва", to="Рязань")
        found = self.client.get(f"/trips/search?from=МОСКВА&to=тула&date={self.departure_date}",
                                headers=self.auth(passenger))
        self.assertEqual(200, found.status_code)
        self.assertEqual(1, len(found.get_json()))
        none = self.client.get(f"/trips/search?from=Москва&to=Тверь&date={self.departure_date}",
                               headers=self.auth(passenger))
        self.assertEqual(0, len(none.get_json()))

    # ---------- бронирование (4) ----------
    def test_booking_decreases_free_seats(self):
        driver = self.sign_up("b-driver@example.com")
        passenger = self.sign_up("b-pass@example.com")
        trip_id = self.new_trip(driver, seats=3).get_json()["id"]
        self.assertEqual(201, self.book(passenger, trip_id, seats=2).status_code)
        trip = self.client.get(f"/trips/{trip_id}", headers=self.auth(passenger)).get_json()
        self.assertEqual(1, trip["seatsFree"])

    def test_cannot_book_more_seats_than_free(self):
        driver = self.sign_up("o-driver@example.com")
        p1 = self.sign_up("o-p1@example.com")
        p2 = self.sign_up("o-p2@example.com")
        trip_id = self.new_trip(driver, seats=2).get_json()["id"]
        self.assertEqual(201, self.book(p1, trip_id, seats=2).status_code)
        r = self.book(p2, trip_id, seats=1)
        self.assertEqual(409, r.status_code)
        self.assertIn("осталось 0", r.get_json()["error"])

    def test_driver_cannot_book_own_trip_and_nobody_books_twice(self):
        driver = self.sign_up("d-driver@example.com")
        passenger = self.sign_up("d-pass@example.com")
        trip_id = self.new_trip(driver, seats=3).get_json()["id"]
        self.assertEqual(409, self.book(driver, trip_id).status_code)
        self.assertEqual(201, self.book(passenger, trip_id).status_code)
        self.assertEqual(409, self.book(passenger, trip_id).status_code)

    def test_cancel_booking_returns_seat(self):
        driver = self.sign_up("c-driver@example.com")
        passenger = self.sign_up("c-pass@example.com")
        trip_id = self.new_trip(driver, seats=2).get_json()["id"]
        self.book(passenger, trip_id, seats=2)
        cancel = self.client.delete(f"/trips/{trip_id}/bookings", headers=self.auth(passenger))
        self.assertEqual(204, cancel.status_code)
        trip = self.client.get(f"/trips/{trip_id}", headers=self.auth(driver)).get_json()
        self.assertEqual(2, trip["seatsFree"])

    # ---------- права и целостность (3) ----------
    def test_only_driver_can_edit_or_delete_trip(self):
        driver = self.sign_up("e-driver@example.com")
        other = self.sign_up("e-other@example.com")
        trip_id = self.new_trip(driver).get_json()["id"]
        edit = self.client.patch(f"/trips/{trip_id}", headers=self.auth(other), json={"seatsTotal": 5})
        self.assertEqual(403, edit.status_code)
        self.assertEqual(403, self.client.delete(f"/trips/{trip_id}", headers=self.auth(other)).status_code)
        ok = self.client.patch(f"/trips/{trip_id}", headers=self.auth(driver), json={"seatsTotal": 5})
        self.assertEqual(200, ok.status_code)
        self.assertEqual(5, ok.get_json()["seatsTotal"])

    def test_cannot_shrink_seats_below_booked(self):
        driver = self.sign_up("k-driver@example.com")
        passenger = self.sign_up("k-pass@example.com")
        trip_id = self.new_trip(driver, seats=4).get_json()["id"]
        self.book(passenger, trip_id, seats=3)
        r = self.client.patch(f"/trips/{trip_id}", headers=self.auth(driver), json={"seatsTotal": 2})
        self.assertEqual(409, r.status_code)

    def test_deleting_trip_removes_bookings(self):
        driver = self.sign_up("x-driver@example.com")
        passenger = self.sign_up("x-pass@example.com")
        trip_id = self.new_trip(driver).get_json()["id"]
        self.book(passenger, trip_id)
        self.assertEqual(1, len(self.client.get("/me/bookings", headers=self.auth(passenger)).get_json()))
        self.assertEqual(204, self.client.delete(f"/trips/{trip_id}", headers=self.auth(driver)).status_code)
        self.assertEqual(0, len(self.client.get("/me/bookings", headers=self.auth(passenger)).get_json()))

    # ---------- фильтры и сортировка поиска: US-9 (4) ----------
    def test_search_filters_by_min_seats_and_max_price(self):
        driver = self.sign_up("f-driver@example.com")
        passenger = self.sign_up("f-pass@example.com")
        self.new_trip(driver, seats=2, price=300, at=self.at("08:00"))
        self.new_trip(driver, seats=4, price=900, at=self.at("10:00"))
        self.new_trip(driver, seats=4, price=None, at=self.at("12:00"))
        seats = self.search(passenger, minSeats=3).get_json()
        self.assertEqual([900, None], [t["price"] for t in seats])
        cheap = self.search(passenger, maxPrice=500).get_json()
        self.assertEqual([300], [t["price"] for t in cheap])   # поездка без цены под фильтр не попадает
        both = self.search(passenger, minSeats=3, maxPrice=1000).get_json()
        self.assertEqual([900], [t["price"] for t in both])

    def test_search_sorts_by_price_with_unpriced_last(self):
        driver = self.sign_up("p-driver@example.com")
        passenger = self.sign_up("p-pass@example.com")
        self.new_trip(driver, price=900, at=self.at("08:00"))
        self.new_trip(driver, price=None, at=self.at("09:00"))
        self.new_trip(driver, price=300, at=self.at("10:00"))
        by_time = self.search(passenger).get_json()
        self.assertEqual([900, None, 300], [t["price"] for t in by_time])
        by_price = self.search(passenger, sort="price").get_json()
        self.assertEqual([300, 900, None], [t["price"] for t in by_price])

    def test_search_filters_by_departure_time_window(self):
        driver = self.sign_up("w-driver@example.com")
        passenger = self.sign_up("w-pass@example.com")
        for hhmm in ("07:00", "12:00", "19:00"):
            self.new_trip(driver, at=self.at(hhmm))
        window = self.search(passenger, departAfter=self.at("09:00"),
                             departBefore=self.at("15:00")).get_json()
        self.assertEqual([self.at("12:00")], [t["departureAt"] for t in window])
        evening = self.search(passenger, departAfter=self.at("15:00")).get_json()
        self.assertEqual([self.at("19:00")], [t["departureAt"] for t in evening])

    def test_search_rejects_invalid_filters(self):
        passenger = self.sign_up("v-pass@example.com")
        for bad_params in ({"sort": "random"}, {"minSeats": 0}, {"minSeats": 9}, {"minSeats": "abc"},
                           {"maxPrice": -5}, {"departAfter": "вечером"},
                           {"departAfter": self.at("15:00"), "departBefore": self.at("09:00")}):
            r = self.search(passenger, **bad_params)
            self.assertEqual(422, r.status_code, bad_params)

    # ---------- профиль: US-10 (3) ----------
    def test_profile_can_be_read_updated_and_cleared(self):
        token = self.sign_up("me@example.com")
        self.assertEqual(401, self.client.get("/me").status_code)
        first = self.client.get("/me", headers=self.auth(token)).get_json()
        self.assertEqual("me@example.com", first["email"])
        self.assertIsNone(first["contact"])
        upd = self.client.patch("/me", headers=self.auth(token), json={
            "name": "  Иван  ", "contact": "@ivan_driver", "about": "Еду из Москвы в Тулу по пятницам"})
        self.assertEqual(200, upd.status_code)
        self.assertEqual("Иван", upd.get_json()["name"])
        self.assertEqual("@ivan_driver", upd.get_json()["contact"])
        cleared = self.client.patch("/me", headers=self.auth(token), json={"contact": ""}).get_json()
        self.assertIsNone(cleared["contact"])
        self.assertEqual("Еду из Москвы в Тулу по пятницам", cleared["about"])   # остальное не тронуто

    def test_profile_validation(self):
        token = self.sign_up("pv@example.com")
        patch = lambda body: self.client.patch("/me", headers=self.auth(token), json=body).status_code
        self.assertEqual(422, patch({}))
        self.assertEqual(422, patch({"name": "   "}))
        self.assertEqual(422, patch({"contact": "x" * 101}))
        self.assertEqual(422, patch({"about": "x" * 301}))
        self.assertEqual(422, patch({"contact": 12345}))

    def test_contacts_are_visible_only_to_booking_participants(self):
        driver = self.sign_up("ct-driver@example.com")
        passenger = self.sign_up("ct-pass@example.com")
        stranger = self.sign_up("ct-stranger@example.com")
        self.client.patch("/me", headers=self.auth(driver),
                          json={"contact": "+7 900 000-00-01", "about": "Вожу аккуратно"})
        self.client.patch("/me", headers=self.auth(passenger), json={"contact": "@passenger"})
        trip_id = self.new_trip(driver, seats=3).get_json()["id"]
        get = lambda token: self.client.get(f"/trips/{trip_id}", headers=self.auth(token)).get_json()

        before = get(passenger)                      # до брони контакт водителя скрыт, «о себе» открыто
        self.assertNotIn("driverContact", before)
        self.assertEqual("Вожу аккуратно", before["driverAbout"])
        self.book(passenger, trip_id, seats=2)
        after = get(passenger)                       # после брони пассажир видит контакт водителя
        self.assertEqual("+7 900 000-00-01", after["driverContact"])
        self.assertEqual(2, after["mySeats"])
        self.assertNotIn("passengers", after)        # а список пассажиров ему не виден
        self.assertNotIn("driverContact", get(stranger))   # посторонний не видит ничего лишнего
        self.assertNotIn("passengers", get(stranger))
        own = get(driver)                            # водитель видит пассажиров и их контакты
        self.assertTrue(own["isDriver"])
        self.assertEqual([{"name": "User ct-pass@example.com", "contact": "@passenger", "seats": 2}],
                         own["passengers"])
        self.assertNotIn("contact", str(self.search(stranger, date=self.departure_date).get_json()))

    # ---------- доступ из браузера: CORS (2) ----------
    def test_cors_preflight_allowed_for_client_origin(self):
        r = self.client.options("/trips", headers={
            "Origin": ORIGIN, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type"})
        self.assertEqual(204, r.status_code)
        self.assertEqual(ORIGIN, r.headers["Access-Control-Allow-Origin"])
        self.assertIn("Authorization", r.headers["Access-Control-Allow-Headers"])
        self.assertIn("PATCH", r.headers["Access-Control-Allow-Methods"])

    def test_cors_blocks_unknown_origin(self):
        pre = self.client.options("/trips", headers={
            "Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
        self.assertEqual(403, pre.status_code)
        r = self.client.get("/health", headers={"Origin": "http://evil.example"})
        self.assertNotIn("Access-Control-Allow-Origin", r.headers)
        ok = self.client.get("/health", headers={"Origin": ORIGIN})
        self.assertEqual(ORIGIN, ok.headers["Access-Control-Allow-Origin"])


    # ---------- отзывы и уведомления (US-11, US-12) ----------
    def test_booking_creates_private_driver_notification(self):
        driver = self.sign_up("notify-driver@example.com")
        passenger = self.sign_up("notify-passenger@example.com")
        trip_id = self.new_trip(driver).get_json()["id"]
        self.assertEqual(201, self.book(passenger, trip_id).status_code)
        driver_notes = self.client.get("/me/notifications", headers=self.auth(driver))
        passenger_notes = self.client.get("/me/notifications", headers=self.auth(passenger))
        self.assertEqual(200, driver_notes.status_code)
        self.assertEqual(1, len(driver_notes.get_json()))
        self.assertEqual("NEW_BOOKING", driver_notes.get_json()[0]["kind"])
        self.assertEqual([], passenger_notes.get_json())

    def test_notification_can_be_marked_read_only_by_owner(self):
        driver = self.sign_up("read-driver@example.com")
        passenger = self.sign_up("read-passenger@example.com")
        trip_id = self.new_trip(driver).get_json()["id"]
        self.book(passenger, trip_id)
        note_id = self.client.get("/me/notifications", headers=self.auth(driver)).get_json()[0]["id"]
        denied = self.client.patch(f"/me/notifications/{note_id}/read", headers=self.auth(passenger), json={})
        self.assertEqual(404, denied.status_code)
        read = self.client.patch(f"/me/notifications/{note_id}/read", headers=self.auth(driver), json={})
        self.assertEqual(200, read.status_code)
        self.assertTrue(self.client.get("/me/notifications", headers=self.auth(driver)).get_json()[0]["read"])

    def test_review_requires_booking_and_completed_trip(self):
        driver = self.sign_up("review-driver@example.com")
        passenger = self.sign_up("review-passenger@example.com")
        outsider = self.sign_up("review-outsider@example.com")
        trip_id = self.new_trip(driver).get_json()["id"]
        no_booking = self.client.post(f"/trips/{trip_id}/reviews", headers=self.auth(outsider),
                                      json={"rating": 5, "comment": "Отлично"})
        self.assertEqual(403, no_booking.status_code)
        early = self.client.post(f"/trips/{trip_id}/reviews", headers=self.auth(passenger),
                                 json={"rating": 5, "comment": "Отлично"})
        self.book(passenger, trip_id)
        early = self.client.post(f"/trips/{trip_id}/reviews", headers=self.auth(passenger),
                                 json={"rating": 5, "comment": "Отлично"})
        self.assertEqual(409, early.status_code)

    def test_review_after_trip_updates_driver_average_and_is_unique(self):
        import time
        driver = self.sign_up("rating-driver@example.com")
        passenger = self.sign_up("rating-passenger@example.com")
        soon = iso(datetime.now(timezone.utc) + timedelta(seconds=3))
        trip_id = self.new_trip(driver, at=soon).get_json()["id"]
        self.assertEqual(201, self.book(passenger, trip_id).status_code)
        time.sleep(3.2)
        review = self.client.post(f"/trips/{trip_id}/reviews", headers=self.auth(passenger),
                                  json={"rating": 4, "comment": "Всё хорошо"})
        self.assertEqual(201, review.status_code)
        duplicate = self.client.post(f"/trips/{trip_id}/reviews", headers=self.auth(passenger),
                                     json={"rating": 5})
        self.assertEqual(409, duplicate.status_code)
        trip = self.client.get(f"/trips/{trip_id}", headers=self.auth(driver)).get_json()
        self.assertEqual(4.0, trip["driverRating"])
        self.assertEqual(1, trip["driverReviewCount"])
        notes = self.client.get("/me/notifications", headers=self.auth(driver)).get_json()
        self.assertTrue(any(n["kind"] == "NEW_REVIEW" for n in notes))


if __name__ == "__main__":
    unittest.main()
