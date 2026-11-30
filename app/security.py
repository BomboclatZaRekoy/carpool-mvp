"""Хеширование паролей (PBKDF2-HMAC-SHA256 со случайной солью) и выпуск/проверка JWT."""
import base64
import hashlib
import hmac
import os
import time

import jwt

ITERATIONS = 120_000
TOKEN_TTL_SECONDS = 30 * 60
ISSUER = "carpool-api"
AUDIENCE = "carpool-app"


def _derive(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS, dklen=32)


def _enc(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


class Passwords:
    """Формат хранения: salt:hash (Base64)."""

    @staticmethod
    def hash(password: str) -> str:
        salt = os.urandom(16)
        return _enc(salt) + ":" + _enc(_derive(password, salt))

    @staticmethod
    def verify(password: str, stored: str) -> bool:
        try:
            salt_b64, hash_b64 = stored.split(":")
            salt = base64.b64decode(salt_b64)
            expected = base64.b64decode(hash_b64)
        except ValueError:
            return False
        return hmac.compare_digest(expected, _derive(password, salt))

    # Фиктивный хеш: сверяем с ним, если email не найден, чтобы время ответа
    # не выдавало, зарегистрирован ли такой пользователь.
    _dummy = None

    @classmethod
    def dummy_hash(cls) -> str:
        if cls._dummy is None:
            cls._dummy = cls.hash("dummy-password-for-timing")
        return cls._dummy


class Tokens:
    """Токен живёт 30 минут, в subject лежит id пользователя."""

    def __init__(self, secret: str):
        self._secret = secret

    def create(self, user_id: int) -> str:
        now = int(time.time())
        payload = {"iss": ISSUER, "aud": AUDIENCE, "sub": str(user_id),
                   "iat": now, "exp": now + TOKEN_TTL_SECONDS}
        return jwt.encode(payload, self._secret, algorithm="HS256")

    def user_id(self, token: str):
        """Возвращает id пользователя или None, если подпись/срок/адресат не подходят."""
        try:
            data = jwt.decode(token, self._secret, algorithms=["HS256"], issuer=ISSUER,
                              audience=AUDIENCE, options={"require": ["exp", "sub"]})
            return int(data["sub"])
        except (jwt.PyJWTError, ValueError):
            return None
