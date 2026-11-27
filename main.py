"""FastAPI 入口。

启动：``uv run uvicorn main:app --host 0.0.0.0 --port 8000``
或：  ``uv run python main.py``
"""

from __future__ import annotations

from app.api import create_app

app = create_app()


if __name__ == "__main__":
    import uvicorn

    from app.conf import get_app_config

    server = get_app_config().server
    uvicorn.run("main:app", host=server.host, port=server.port, log_config=None)
