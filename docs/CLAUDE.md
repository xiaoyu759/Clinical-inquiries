# CLAUDE.md

本文件为 Claude Code 在本仓库工作时的编码约束。遵循以下规则，不要自行扩展范围。

## 项目一句话

医数通：FastAPI + LangGraph + 混合检索的医疗运营自然语言问数平台。先召回元数据，再生成/校验/修正 SQL，SSE 流式返回。

## 技术栈锁定

- Python >= 3.12，依赖用 `uv` 管理，不要引入 `requirements.txt`
- Web：FastAPI，异步优先
- ORM：SQLAlchemy 2.0 异步
- 编排：LangGraph，模型接入用 LangChain
- 向量库：Qdrant；全文检索：Elasticsearch；元数据库/数仓：MySQL
- Embedding：TEI + BAAI/bge-large-zh-v1.5
- 前端：React + Vite + Tailwind CSS，包管理用 `pnpm`
- 容器：Docker Compose

不要替换上述技术选型，除非用户明确要求。

## 目录职责

- `app/agent/`：LangGraph 图、状态定义、节点函数。节点只做编排，不直接写 SQL 拼接细节。
- `app/api/`：路由、依赖注入、lifespan 资源管理。路由层不写业务逻辑。
- `app/clients/`：MySQL、Qdrant、ES、Embedding 客户端管理，统一在 lifespan 初始化。
- `app/repositories/`：数据访问层，封装对 MySQL/Qdrant/ES 的读写。
- `app/services/`：业务服务层，元数据构建服务与问数查询服务。
- `app/models/`：SQLAlchemy ORM 模型。
- `app/entities/`：业务语义对象。
- `app/prompt/`：Prompt 加载工具，模板文件放 `prompts/`。
- `app/scripts/`：一次性脚本，如元数据知识库构建。
- `prompts/`：Prompt 模板，按节点命名。

## 编码规则

1. **异步优先**：数据库、HTTP、ES、Qdrant 调用一律用 async 客户端。禁止在 async 函数中调用同步阻塞库。
2. **类型标注**：所有公开函数必须有类型标注。Pydantic 模型用于 API 请求/响应和节点间数据结构。
3. **配置集中**：所有配置从 `conf/app_config.yaml` 与 `conf/meta_config.yaml` 加载，禁止硬编码连接串、模型名、端口。
4. **日志**：用 `loguru`，并发请求通过 `ContextVar` 注入 `request_id`，日志中必须带 `request_id`。
5. **Prompt 外置**：所有 Prompt 放 `prompts/` 下的 `.txt` 文件，代码中通过 `app/prompt` 加载，禁止在 Python 字符串里内联长 Prompt。
6. **SQL 安全**：只允许 SELECT。执行前必须经过 EXPLAIN 校验节点。禁止拼接用户输入到 SQL 字符串中。
7. **LLM 输出解析**：SQL 生成/修正节点要求模型只输出 ```sql 代码块，解析时用正则提取，解析失败走修正节点，不要静默吞掉异常。
8. **错误处理**：节点内异常写入 LangGraph 状态，由统一错误节点决定是否重试或终止，并通过 SSE `error` 消息返回。

## LangGraph 约定

- 状态用 `TypedDict` 或 Pydantic 模型定义，字段命名清晰：`query`、`keywords`、`recalled_fields`、`recalled_metrics`、`recalled_values`、`context`、`sql`、`sql_valid`、`error`、`result`。
- 节点函数签名统一为 `async def node_name(state: State) -> dict`，返回状态增量。
- 图定义集中在 `app/agent/graph.py`，节点实现放 `app/agent/nodes/`。
- 新增节点必须在 `AGENTS.md` 的流程表中登记。

## Prompt 约定

- 每个 Prompt 必须包含：任务说明、输入占位符、输出格式、约束规则。
- SQL 生成 Prompt 必须包含"只使用上下文中出现的表和字段"约束。
- 指标相关 Prompt 必须要求遵循元数据口径。
- 修改 Prompt 后，在 `prompts/CHANGELOG.md` 记录变更原因。

## 测试与质量

- 新增节点或服务必须有对应 pytest 测试，放在 `tests/` 下，与 `app/` 结构镜像。
- 接口测试用 `httpx.AsyncClient`。
- 提交前运行 `uv run ruff check .` 和 `uv run pytest`。
- 不要为了让测试通过而放宽 SQL 安全约束。

## 不要做的事

- 不要引入 Celery、Redis 等当前未选型的组件，除非用户明确要求。
- 不要在前端直接拼 SQL 或直连数据库。
- 不要在 Prompt 中暴露真实 API Key 或连接串。
- 不要删除 `README.md` 中"能力边界"一节列出的限制说明，除非对应能力已实现。