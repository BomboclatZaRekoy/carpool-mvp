"""Точка входа: gunicorn запускает app.wsgi:app, для отладки — python -m app.wsgi."""
import os

from .api import create_app
from .config import Settings

app = create_app(Settings.from_env())

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
