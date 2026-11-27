# Clinical Inquiries · 医疗运营问数平台

> 医数通 —— 用一句中文提问，直接拿到**可信**的运营数据。
> FastAPI + LangGraph + 混合检索构建的生产级 NL2SQL Agent，面向医院运营科与科室管理者。

---

## 这是什么

医院运营科想查「上个月各科室门诊量，按人次降序」，传统路径要么写 SQL、要么找信息科排期。
把问题直接丢给大模型生成 SQL 看起来很美，但落到真实业务上会遇到三个硬问题：

| 问题 | 后果 | 本项目的做法 |
|------|------|--------------|
| 模型不知道你的表结构 | 编字段、编表名，SQL 一执行就报错 | 先建**元数据知识库**，字段/指标/取值三段召回后才组装上下文 |
| 模型不知道「门诊量」怎么算 | 用 `COUNT(*)` 冒充，数字看着对、口径全错 | 生成后做**口径机器校验**，与登记口径不一致就明确告警 |
| 除了结果什么都没有 | 出了错无法复盘，医疗场景无法过合规 | 每次问数**落审计表**，谁在何时问了什么、跑了哪条 SQL、返回多少行 |

所以它不是「LLM 拼 SQL 的 Demo」，而是一条**可追溯、可校验、可运维**的查询链路。

## 架构亮点

**① LangGraph 九节点编排：把不确定性关进流程里**

召回三路并行、校验失败自动回环修正、回环次数有上限——生成 SQL 只是其中一步，不是全部。

```mermaid
flowchart TD
    S([自然语言问题]) --> K["1 extract_keywords<br/>指标 / 维度 / 取值"]
    K --> F["2 recall_fields"]
    K --> M["3 recall_metrics"]
    K --> V["4 recall_values"]
    F --> BC["5 build_context<br/>白名单 + 口径过滤"]
    M --> BC
    V --> BC
    BC --> G["6 generate_sql"]
    G --> VD{"7 validate_sql<br/>只读闸门 / 白名单 / 列契约 / EXPLAIN"}
    VD -->|通过| EX["9 execute_sql"]
    VD -->|失败且未超限| FX["8 fix_sql"]
    FX --> VD
    EX --> R([result + warnings])
```

- 节点 2/3/4 走 LangGraph 并行分支，召回耗时取三者最大而非累加；
- 条件边**只有一处**（`validate_sql` 之后），回环上限只读 `state["sql_loop"]`，不会因状态污染变成死循环；
- `build_context`、`validate_sql`、`execute_sql` 全部**不调模型**——确定性的部分不让模型参与，成本与可预测性都更好。

**② 混合检索：三种存储各干擅长的事**

```mermaid
flowchart LR
    Q[关键词] --> QD[(Qdrant<br/>字段 / 指标 语义召回)]
    Q --> ES[(Elasticsearch<br/>字段取值全文召回)]
    QD --> CTX[build_context]
    ES --> CTX
    MY[(MySQL<br/>权威元数据 + 数仓)] -.权威口径.-> CTX
    CTX --> SQL[SQL 生成]
```

语义相近用向量、精确取值用全文、口径与白名单以 MySQL 为准。三者职责不重叠，所以**不会出现「向量库里存了一份过时口径」**的问题。

**③ 口径机器校验：只告警，绝不擅自改对**

拿生成的 SQL 与 `meta_metric` 的表达式/必填过滤/禁止过滤做三元组比对（函数 + 列 + 是否 DISTINCT），给出三态：

| 判定 | 场景 | 用户看到 |
|------|------|----------|
| `ok` | 与登记口径一致 | 无 |
| `conflict` | 明确矛盾（`COUNT(*) AS 门诊量`） | 「计算方式与登记口径不一致…」 |
| `unverified` | 字面判不了（`CASE` 分支、谓词等价写法） | 「未能自动核对…」 |

关键设计：**判定结果只进 `warnings`，永不把 `sql_valid` 置 False**。误判会触发一次多余的修正调用、还可能把正确的 SQL 改坏——宁可在结果里标一句「请核对」，也不假装自己比业务专家更懂口径。

**④ 合规审计与流式交付**

- 一次问数一行 `query_log`：`request_id` / 问题 / 最终 SQL / 状态 / 错误码 / 修正次数 / 行数 / 耗时；
- `rows_preview` **只留前 3 行**，患者身份类列（`patient_id` / `id_card` / `phone`…）命中即**整列丢弃**——不做掩码，`张*伟` 仍能对到人；
- 审计在后台任务里写，客户端中途断开也照常落库，且**写失败不影响已发出的响应**；
- 前端通过 SSE 拿到节点级进度与最终结果，心跳保活、总时限兜底、`result` 与 `error` 终态互斥。

## 技术栈

| 层 | 选型 |
|----|------|
| 编排 | LangGraph（9 节点 + 单条件边回环） |
| 模型接入 | LangChain，OpenAI 兼容接口（chat / fast 双档） |
| 元数据 / 数仓 | MySQL 8.4 + SQLAlchemy 2.0（全异步） |
| 向量检索 | Qdrant |
| 全文检索 | Elasticsearch 8.15 |
| Embedding | TEI + `BAAI/bge-large-zh-v1.5`（1024 维） |
| 后端 | FastAPI + SSE（`StreamingResponse`） |
| 前端 | React 19 + Vite 8 + TypeScript + Tailwind CSS 4 |
| 工程化 | uv / npm · ruff · pytest · Puppeteer e2e · Docker Compose |

## 快速启动

> 前置：Docker Desktop 已启动、Python ≥ 3.12、Node ≥ 20。

**1. 配置环境变量**

```bash
cp .env.example .env
```

必填四项：`MYSQL_ROOT_PASSWORD`、`MEDQ_MYSQL__PASSWORD`（**两者同值**，前者初始化容器 root，
后者是应用连库用的）、`MEDQ_LLM__CHAT__API_KEY`、`MEDQ_LLM__FAST__API_KEY`。
未设置 `MYSQL_ROOT_PASSWORD` 时 `docker compose up` 会直接报错退出，不会起一个弱口令实例。```

**2. 拉起基础服务**

```bash
docker compose up -d          # MySQL / Qdrant / Elasticsearch / TEI
docker compose ps             # 等 mysql、elasticsearch 变成 healthy
```

TEI 需要本地模型目录 `docker/models/bge-large-zh-v1.5/`（镜像内置下载器要求服务端返回
`Content-Range`，镜像站不满足，因此不在容器内下载）：

```bash
huggingface-cli download BAAI/bge-large-zh-v1.5 --local-dir docker/models/bge-large-zh-v1.5
```

**3. 建元数据与知识库**

```bash
python -m app.scripts.init_meta_db      # 元数据三表 + 6 个指标口径
python -m app.scripts.build_meta_kb     # MySQL -> Qdrant / ES（embedding 全量构建）
python -m app.scripts.init_query_log    # 审计表
python -m app.scripts.init_demo_dw      # 演示业务表（4 张表，数据日期相对当天）
```

每条命令都支持 `--check` 复查、可重复执行不翻倍。

**4. 起前后端**

```bash
# 后端
uv run uvicorn main:app --host 127.0.0.1 --port 8010
curl -s http://127.0.0.1:8010/health      # 四项依赖均为 ok 即就绪

# 前端（另开一个终端）
cd frontend && npm install && npm run dev  # http://localhost:5173
```

前端只请求相对路径 `/api/v1/query`，由 Vite 代理转发到 `127.0.0.1:8010`，浏览器侧无跨域、无硬编码主机名。

## 目录结构

```text
.
├── app/
│   ├── agent/          # LangGraph 图、状态、9 个节点（含 _caliber 口径校验纯函数）
│   ├── api/            # 路由、依赖注入、lifespan、错误体、request_id 中间件
│   ├── clients/        # MySQL / Qdrant / ES / Embedding / LLM 客户端
│   ├── repositories/   # 数据访问层
│   ├── services/       # 问数服务（SSE 编排、心跳、审计）、知识库构建
│   ├── models/         # ORM：元数据三表、审计表、业务表
│   └── scripts/        # 初始化脚本与探针
├── conf/               # app_config.yaml / meta_config.yaml
├── docker/             # MySQL 初始化 SQL（元数据 / 演示数仓 / 审计）
├── frontend/           # React 19 前端（组件 / hooks / lib）
├── prompts/            # SQL 生成、修正、关键词抽取模板
├── tests/              # 393 项测试（单元 + 契约 + 集成）
└── docs/               # 详细文档（见下）
```

## 主要接口

| 接口 | 说明 |
|------|------|
| `GET /health` | 真实探活 MySQL / Qdrant / ES / Embedding，任一异常返回 503 并指明是谁挂了 |
| `POST /api/v1/query` | 自然语言问数，`text/event-stream`；`progress` 逐节点推送，终态 `result` 或 `error` |

```bash
curl -sN -X POST http://127.0.0.1:8010/api/v1/query \
  -H "Content-Type: application/json" \
  -d '{"query":"统计上个月各科室门诊量，按人次降序"}'
```

## 工程质量

| 项 | 现状 |
|----|------|
| 后端测试 | `pytest` 393 passed（单元 / 契约 / 真实依赖集成分层） |
| 静态检查 | `ruff check .` 全绿（E/F/W/I/UP/B/ASYNC/RUF） |
| 前端构建 | `npm run build` 通过（gzip ≈ 83 KB） |
| 端到端 | `npm run test:e2e` 30 项断言，覆盖进度态→图表→折叠→口径面板→历史→主题→告警→空结果→中止 |

## 已知边界

- 口径校验是**字面级**的：`COUNT(DISTINCT CASE WHEN … END)` 与等价写法判不了，只会落到 `unverified`；谓词只做字面检测，`admission_date <> discharge_date` 这类等价表达式抓不到；
- 会话历史存在前端 `localStorage`，刷新可恢复「问过什么」，但**不能回放当时的结果**（结果随时会变，重跑一次才可信）——真正的会话回放需要 Redis 类存储，属二期；
- 「数据口径」面板目前是前端占位文案，接口尚未下发口径字段；
- 演示数仓是 4 科室的确定性样例数据，用于验证链路而非压测。

## 更多文档

| 文档 | 内容 |
|------|------|
| [`docs/README.md`](docs/README.md) | 完整手册：接口契约、事件协议、审计表结构、踩坑记录、前端说明 |
| [`docs/RESUME.md`](docs/RESUME.md) | 项目总结（面试视角）：背景、技术栈、四个核心难点与解法 |
| [`docs/AGENTS.md`](docs/AGENTS.md) | 运行时 Agent 节点登记表与流程规则 |
| [`docs/CLAUDE.md`](docs/CLAUDE.md) | 仓库编码约束（技术栈锁定、目录职责、禁止事项） |
