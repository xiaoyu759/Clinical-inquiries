"""pytest 全局配置：路径、公共 fixture、基础设施可用性探测。"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.conf import (  # noqa: E402 - 需先修好 sys.path
    AppConfig,
    ElasticsearchConfig,
    EmbeddingConfig,
    MySQLConfig,
    QdrantConfig,
)

# 真实连接测试默认关闭，避免 CI/本机无容器时误报
RUN_INTEGRATION = os.getenv("MEDQ_IT") == "1"


def port_open(host: str, port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@pytest.fixture
def app_config() -> AppConfig:
    """确定性配置：不依赖 yaml 占位符，口令含特殊字符以校验转义。"""
    return AppConfig(
        mysql=MySQLConfig(
            host="127.0.0.1",
            port=3307,
            user="ops",
            password="p@ss:w/rd",
            database="dw",
            pool_size=4,
            max_overflow=6,
        ),
        qdrant=QdrantConfig(host="127.0.0.1", http_port=6333, grpc_port=6334),
        elasticsearch=ElasticsearchConfig(
            hosts=["http://127.0.0.1:9200"],
            username="elastic",
            password="es-pwd",
        ),
        embedding=EmbeddingConfig(dimension=8, batch_size=2),
    )


@pytest.fixture
def placeholder_config() -> AppConfig:
    """模拟 .env 未配置的状态：敏感项仍是 <PLACEHOLDER>。"""
    return AppConfig()
