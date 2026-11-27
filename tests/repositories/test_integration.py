"""真实连接集成测试（默认跳过）。

开启方式：``MEDQ_IT=1`` 且 ``.env`` 里已配置真实 MySQL 凭据。
未开启时 pytest 直接 skip，不阻塞离线测试。
"""

from __future__ import annotations

import pytest

from tests.conftest import RUN_INTEGRATION, port_open

pytestmark = pytest.mark.skipif(not RUN_INTEGRATION, reason="真实连接测试需显式开启：MEDQ_IT=1")


async def test_mysql_execute_query_and_explain_against_real_db() -> None:
    from app.clients import MySQLClient
    from app.conf import get_app_config
    from app.repositories import MySQLRepository

    cfg = get_app_config()
    if not port_open(cfg.mysql.host, cfg.mysql.port):
        pytest.skip(f"MySQL 端口未开放: {cfg.mysql.host}:{cfg.mysql.port}")

    client = MySQLClient(cfg.mysql)
    await client.connect()
    try:
        repo = MySQLRepository(client.sessionmaker)
        result = await repo.execute_query("SELECT 1 AS ok")
        assert result.rows[0]["ok"] == 1
        plan = await repo.explain("SELECT 1")
        assert plan and "select_type" in plan[0]
        with pytest.raises(Exception, match="只允许"):
            await repo.execute_query("DELETE FROM meta_field WHERE 1 = 0")
    finally:
        await client.close()
