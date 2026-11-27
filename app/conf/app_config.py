"""应用运行时配置加载器（app_config.yaml）。

优先级：显式传参 > 环境变量(MEDQ_*) > .env > conf/app_config.yaml > 字段默认值

约定：
- YAML 只描述非敏感默认值；敏感项在 YAML 中是 ``<PLACEHOLDER>``，真实值来自
  环境变量或 .env（见 :func:`AppConfig.assert_ready`）。
- 嵌套字段的环境变量覆盖用双下划线：``MEDQ_MYSQL__PASSWORD``。
- 配置对象全局单例懒加载，lifespan 中调用一次，禁止各模块自行读 YAML。
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote_plus

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONF_DIR = REPO_ROOT / "conf"
DEFAULT_APP_CONFIG_PATH = CONF_DIR / "app_config.yaml"

ENV_PREFIX = "MEDQ_"
ENV_CONFIG_FILE = "MEDQ_CONFIG_FILE"
PLACEHOLDER_RE = re.compile(r"^<[A-Z0-9_]+>$")


def _app_config_path() -> Path:
    """允许通过 MEDQ_CONFIG_FILE 指向别的配置文件（测试 / 多环境）。"""
    override = os.getenv(ENV_CONFIG_FILE)
    return Path(override).expanduser() if override else DEFAULT_APP_CONFIG_PATH


class AppMeta(BaseModel):
    name: str = "medical-query-agent"
    env: Literal["dev", "test", "prod"] = "dev"
    debug: bool = False


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8000
    sse_heartbeat_seconds: int = 15
    sse_deadline_seconds: int = 60  # 单次问数 SSE 流的总时限，超时下发 error 后正常结束
    cors_origins: list[str] = Field(default_factory=list)


class LoggingConfig(BaseModel):
    level: str = "INFO"
    dir: str = "logs"
    rotation: str = "20 MB"
    retention: str = "14 days"
    enqueue: bool = True


class MySQLConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 3306
    user: str = "<MYSQL_USER>"
    password: SecretStr = SecretStr("<MYSQL_PASSWORD>")
    database: str = "<BUSINESS_DB>"
    pool_size: int = 10
    max_overflow: int = 20
    pool_recycle: int = 1800
    echo: bool = False

    @property
    def sqlalchemy_url(self) -> str:
        """SQLAlchemy 异步 URL（asyncmy 驱动）。注意：含明文口令，禁止打印/落日志。"""
        return (
            f"mysql+asyncmy://{quote_plus(self.user)}:"
            f"{quote_plus(self.password.get_secret_value())}"
            f"@{self.host}:{self.port}/{self.database}?charset=utf8mb4"
        )

    @property
    def safe_url(self) -> str:
        """脱敏 URL，可安全写日志。"""
        return f"mysql+asyncmy://{self.user}:***@{self.host}:{self.port}/{self.database}"


class QdrantConfig(BaseModel):
    host: str = "127.0.0.1"
    http_port: int = 6333
    grpc_port: int = 6334
    prefer_grpc: bool = True
    api_key: SecretStr = SecretStr("<QDRANT_API_KEY>")
    timeout_seconds: int = 10

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.http_port}"

    @property
    def effective_api_key(self) -> str | None:
        """占位符或空串一律视为「无鉴权」，避免把 <QDRANT_API_KEY> 当 token 发出去。"""
        value = self.api_key.get_secret_value().strip()
        if not value or PLACEHOLDER_RE.match(value):
            return None
        return value


class ElasticsearchConfig(BaseModel):
    hosts: list[str] = Field(default_factory=lambda: ["http://127.0.0.1:9200"])
    username: str = "<ES_USERNAME>"
    password: SecretStr = SecretStr("<ES_PASSWORD>")
    timeout_seconds: int = 10
    max_retries: int = 2

    @property
    def effective_auth(self) -> tuple[str, str] | None:
        """占位符视为「未配置鉴权」，避免把 <ES_USERNAME> 当账号发出去。"""
        username = self.username.strip()
        password = self.password.get_secret_value().strip()
        if not username or PLACEHOLDER_RE.match(username) or not password:
            return None
        return username, password


class EmbeddingConfig(BaseModel):
    base_url: str = "http://127.0.0.1:8080"
    model: str = "BAAI/bge-large-zh-v1.5"
    dimension: int = 1024
    batch_size: int = 32
    timeout_seconds: int = 30


class LLMProfile(BaseModel):
    base_url: str = "<OPENAI_COMPATIBLE_BASE_URL>"
    api_key: SecretStr = SecretStr("<LLM_API_KEY>")
    model: str = "<CHAT_MODEL_NAME>"
    temperature: float = 0.0
    max_tokens: int = 2048
    timeout_seconds: int = 60


class LLMConfig(BaseModel):
    chat: LLMProfile = Field(default_factory=LLMProfile)  # SQL 生成/校验/修正
    fast: LLMProfile = Field(default_factory=LLMProfile)  # 关键词抽取


class RetrievalConfig(BaseModel):
    field_top_k: int = 8
    metric_top_k: int = 6
    value_top_k: int = 10
    score_threshold: float = 0.35


class SqlLoopConfig(BaseModel):
    """validate_sql ⇄ fix_sql 回环参数，仅用于初始化 state["sql_loop"]。"""

    max_retries: int = 2


class AgentConfig(BaseModel):
    sql_loop: SqlLoopConfig = Field(default_factory=SqlLoopConfig)
    query_timeout_seconds: int = 30
    max_result_rows: int = 1000


class AppConfig(BaseSettings):
    """全部运行时配置。不可变，加载后禁止就地修改。"""

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter="__",
        env_file=(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        frozen=True,
    )

    app: AppMeta = Field(default_factory=AppMeta)
    server: ServerConfig = Field(default_factory=ServerConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    mysql: MySQLConfig = Field(default_factory=MySQLConfig)
    qdrant: QdrantConfig = Field(default_factory=QdrantConfig)
    elasticsearch: ElasticsearchConfig = Field(default_factory=ElasticsearchConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            YamlConfigSettingsSource(
                settings_cls,
                yaml_file=_app_config_path(),
                yaml_file_encoding="utf-8",
            ),
            file_secret_settings,
        )

    # --- 自检 -----------------------------------------------------------------
    def unresolved_placeholders(self) -> list[str]:
        """返回仍是 <PLACEHOLDER> 的配置路径，用于启动前自检。"""
        return find_unresolved_placeholders(self)

    def assert_ready(self, *, require: Iterable[str] | None = None) -> None:
        """启动前调用：占位符未替换直接抛错，避免拿假凭据去连库。

        ``require`` 用于「只依赖部分基础设施」的脚本：例如 ``require=("mysql",)``
        表示本次只用 MySQL，LLM 的 Key 还没配也不该拦住建表/灌数据。
        缺省（``None``）检查全部配置，FastAPI 启动走这条路径。
        """
        missing = self.unresolved_placeholders()
        if require is not None:
            prefixes = tuple(f"{p}." if not p.endswith(".") else p for p in require)
            missing = [item for item in missing if item.startswith(prefixes)]
        if missing:
            raise RuntimeError(
                "配置存在未替换的占位符，请通过环境变量或 .env 提供真实值：" + ", ".join(missing)
            )


def find_unresolved_placeholders(model: BaseModel, prefix: str = "") -> list[str]:
    """递归扫描配置树中的 ``<PLACEHOLDER>`` 值。"""
    found: list[str] = []
    for field_name in type(model).model_fields:
        path = f"{prefix}{field_name}"
        value = getattr(model, field_name)
        if isinstance(value, BaseModel):
            found.extend(find_unresolved_placeholders(value, f"{path}."))
        elif isinstance(value, SecretStr):
            if PLACEHOLDER_RE.match(value.get_secret_value().strip()):
                found.append(path)
        elif isinstance(value, str):
            if PLACEHOLDER_RE.match(value.strip()):
                found.append(path)
        elif isinstance(value, (list, tuple)):
            found.extend(
                f"{path}[{i}]"
                for i, item in enumerate(value)
                if isinstance(item, str) and PLACEHOLDER_RE.match(item.strip())
            )
    return found


@lru_cache(maxsize=1)
def get_app_config() -> AppConfig:
    """进程内单例。测试或热更新时调用 :func:`reload_app_config`。"""
    return AppConfig()


def reload_app_config() -> AppConfig:
    get_app_config.cache_clear()
    return get_app_config()
