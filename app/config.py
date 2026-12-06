"""Настройки сервера из переменных окружения (в Docker их задаёт compose.yaml)."""
import base64
import os
import secrets
from dataclasses import dataclass, field

DEFAULT_CORS_ORIGINS = ["http://localhost:5500", "http://127.0.0.1:5500"]


@dataclass
class Settings:
    jwt_secret: str
    # postgresql://хост:порт/база  или  sqlite:///:memory: (для автотестов)
    db_url: str = "postgresql://localhost:5432/carpool"
    db_user: str = "carpool"
    db_password: str = "carpool"
    # Адреса, с которых веб-клиенту разрешено обращаться к API (CORS)
    cors_origins: list = field(default_factory=lambda: list(DEFAULT_CORS_ORIGINS))

    @staticmethod
    def from_env() -> "Settings":
        secret = os.environ.get("JWT_SECRET", "")
        if len(secret) < 32:
            print("JWT_SECRET не задан или короче 32 символов: создан временный ключ, "
                  "токены перестанут работать после перезапуска", flush=True)
            secret = base64.b64encode(secrets.token_bytes(48)).decode()
        origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
        return Settings(
            jwt_secret=secret,
            db_url=os.environ.get("DATABASE_URL") or os.environ.get("DB_URL", "postgresql://localhost:5432/carpool"),
            db_user=os.environ.get("DB_USER", "carpool"),
            db_password=os.environ.get("DB_PASSWORD", "carpool"),
            cors_origins=origins or list(DEFAULT_CORS_ORIGINS),
        )
