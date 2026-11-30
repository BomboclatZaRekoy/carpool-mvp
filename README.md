# Поиск попутчиков: MVP (сервер, веб-клиент, сайт-визитка)

REST API для веб-приложения «Поиск попутчиков» (этап 2 курсовой работы). Клиент: адаптивная веб-страница на HTML, CSS и JavaScript (этап 3).
Стек: Python 3.12, Flask, PostgreSQL 16 (psycopg), JWT (PyJWT), gunicorn, Docker. Для автотестов используется SQLite в памяти.

## Запуск в Docker (macOS, Терминал)

Нужен Docker Desktop для Mac (должен быть запущен). В папке проекта:

```bash
cp .env.example .env               # затем откройте .env и задайте DB_PASSWORD и JWT_SECRET (от 32 символов)
docker compose up --build -d
docker compose ps                  # оба контейнера должны быть Up, db — healthy
docker compose logs api            # лог сервера
curl http://localhost:8080/health
```

Остановить: `docker compose down` (данные БД сохраняются в томе `pgdata`; `docker compose down -v` удалит и их).

## Автотесты (без Docker)

Нужен Python 3.10 или новее.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 -m unittest discover -s tests -t . -v
```

Тесты используют базу SQLite в памяти, Docker и PostgreSQL для них не нужны. В конце вывода должно быть `Ran 19 tests` и `OK`.

## Запуск без Docker (для отладки)

```bash
docker compose up -d db            # в compose у сервиса db добавьте ports: ["5432:5432"]
source .venv/bin/activate
DB_URL=postgresql://localhost:5432/carpool DB_PASSWORD=ваш_пароль JWT_SECRET=строка_от_32_символов python3 -m app.wsgi
```

Для быстрой проверки без PostgreSQL: `DB_URL=sqlite:///:memory: python3 -m app.wsgi` (данные живут, пока сервер запущен).

## Веб-клиент и CORS

Браузер не пускает страницу с одного адреса к серверу с другого (например, `localhost:5500` → `localhost:8080`), если сервер явно не разрешил это. Поэтому в сервере есть проверка CORS (файл `app/api.py`). Разрешённые адреса клиента задаются переменной `CORS_ORIGINS` в `.env` (через запятую); по умолчанию это `http://localhost:5500` и `http://127.0.0.1:5500`. Разрешены заголовки `Authorization` и `Content-Type` и методы GET, POST, PATCH, DELETE. С других адресов предварительный запрос получает 403.

Если клиент открывают с другого адреса (GitHub Pages с реальным сервером или телефон в той же сети), добавьте его в `CORS_ORIGINS` и перезапустите: `docker compose up -d`. Например: `CORS_ORIGINS=http://localhost:5500,https://ВАШ_ЛОГИН.github.io`.

Проверить CORS без браузера (в ответе должен быть заголовок `Access-Control-Allow-Origin: http://localhost:5500`):

```bash
curl -i -X OPTIONS http://localhost:8080/trips \
  -H "Origin: http://localhost:5500" \
  -H "Access-Control-Request-Method: POST" \
  -H "Access-Control-Request-Headers: authorization,content-type"
```

Клиент лежит в папке `docs/app/` и запускается так:

```bash
cd docs/app
python3 -m http.server 5500
```

После этого откройте http://localhost:5500.

## Быстрая проверка API (curl)

```bash
BASE=http://localhost:8080
JSON='Content-Type: application/json'

curl -s -X POST $BASE/auth/register -H "$JSON" -d '{"email":"driver@example.com","name":"Иван","password":"Passw0rd123"}'
curl -s -X POST $BASE/auth/register -H "$JSON" -d '{"email":"pass@example.com","name":"Мария","password":"Passw0rd123"}'

TOKEN_D=$(curl -s -X POST $BASE/auth/login -H "$JSON" -d '{"email":"driver@example.com","password":"Passw0rd123"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
TOKEN_P=$(curl -s -X POST $BASE/auth/login -H "$JSON" -d '{"email":"pass@example.com","password":"Passw0rd123"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')

# дата поездки должна быть в будущем
curl -i -X POST $BASE/trips -H "Authorization: Bearer $TOKEN_D" -H "$JSON" \
  -d '{"fromCity":"Москва","toCity":"Тула","departureAt":"2026-12-15T09:00:00Z","seatsTotal":3,"price":500}'

curl -i -G $BASE/trips/search --data-urlencode "from=Москва" --data-urlencode "to=Тула" --data-urlencode "date=2026-12-15" -H "Authorization: Bearer $TOKEN_P"
curl -i -X POST $BASE/trips/1/bookings -H "Authorization: Bearer $TOKEN_P" -H "$JSON" -d '{"seats":2}'
curl -i $BASE/trips/1 -H "Authorization: Bearer $TOKEN_P"        # seatsFree = 1
curl -i -X POST $BASE/trips/1/bookings -H "Authorization: Bearer $TOKEN_D" -H "$JSON" -d '{"seats":1}'   # 409: нельзя бронировать свою поездку
```

Ошибки сервера возвращаются как JSON `{"error": "..."}` с кодами 401, 403, 404, 409, 422.


## Интерактивная документация Swagger

После запуска контейнеров откройте Swagger UI: `http://localhost:8080/docs/`.
OpenAPI-схема доступна в JSON по адресу `http://localhost:8080/openapi.json`.

Для защищённых методов сначала выполните `POST /auth/login`, скопируйте поле `token`,
нажмите **Authorize** в Swagger UI и вставьте токен без слова `Bearer`. После этого
можно выполнять запросы к защищённым эндпоинтам прямо из интерфейса.

## Адреса API

| Метод | Адрес | Доступ | Описание |
|---|---|---|---|
| GET | /health | открыт | проверка сервера и БД |
| POST | /auth/register | открыт | регистрация |
| POST | /auth/login | открыт | вход, возвращает JWT (30 минут) |
| GET | /trips/search?from=&to=&date= | токен | поиск поездок по маршруту и дате |
| POST | /trips | токен | создать поездку |
| GET | /trips/{id} | токен | карточка поездки |
| PATCH | /trips/{id} | водитель | изменить или отменить поездку |
| DELETE | /trips/{id} | водитель | удалить поездку |
| POST | /trips/{id}/bookings | токен | забронировать место |
| DELETE | /trips/{id}/bookings | токен | отменить свою бронь |
| GET | /me/trips | токен | мои поездки (как водитель) |
| GET | /me/bookings | токен | мои брони (как пассажир) |

## Состав репозитория

| Папка | Что внутри |
|---|---|
| корень (`app/`, `tests/`, `Dockerfile`, `compose.yaml`) | серверная часть: Python + Flask, PostgreSQL, Docker |
| `docs/` | то, что публикует GitHub Pages: на главной сайт-визитка проекта (`docs/index.html`), открывается и двойным щелчком |
| `docs/app/` | веб-клиент (HTML, CSS, JavaScript), на Pages доступен по адресу `/app/`; запуск и демо-режим описаны в `docs/app/README.md` |

## Структура сервера

```
app/
  wsgi.py       точка входа (gunicorn app.wsgi:app)
  config.py     настройки из окружения (в том числе CORS_ORIGINS)
  api.py        маршруты, CORS, JWT-проверка, валидация, бизнес-логика
  openapi.py    OpenAPI 3.0 спецификация для Swagger UI
  db.py         таблицы users, trips, bookings и транзакции (PostgreSQL / SQLite)
  security.py   хеширование паролей (PBKDF2) и JWT
tests/test_api.py   автотесты API (19 тестов)
requirements.txt, Dockerfile, compose.yaml, .env.example
```
