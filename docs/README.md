# 医数通 · 医疗运营自助问数平台

> 用自然语言查询医院运营数据，基于 FastAPI + LangGraph + 混合检索的垂直行业问数 Agent。

## 项目定位

医数通面向医院运营科、科室管理者，让非技术用户用中文提问即可查询门诊量、药品收入、平均住院日等运营指标。系统不直接把问题丢给大模型生成 SQL，而是先构建元数据知识库，再做字段/指标/取值的混合召回，最后由 LangGraph 编排多阶段流程完成 SQL 生成、校验、修正与执行，并以 SSE 流式返回进度和结果。

## 核心能力

- **自然语言问数**：支持指标查询、按维度分组、按取值筛选、相对时间表达
- **混合检索**：Qdrant 做字段与指标语义召回，Elasticsearch 做字段取值全文检索，MySQL 保存权威元数据
- **多阶段 SQL 闭环**：关键词抽取 → 多路召回 → 上下文构建 → SQL 生成 → EXPLAIN 校验 → 错误修正 → 执行
- **流式交付**：通过 SSE 推送节点进度、最终结果和错误消息
- **医疗指标口径约束**：指标计算严格遵循元数据中定义的口径，避免模型按字面误解

## 技术栈

| 模块 | 技术 |
|------|------|
| 教学数仓 / 元数据库 | MySQL + SQLAlchemy（异步） |
| 向量检索 | Qdrant |
| 全文检索 | Elasticsearch |
| Embedding | TEI + BAAI/bge-large-zh-v1.5 |
| 智能体编排 | LangGraph |
| 模型接入 | LangChain（兼容 OpenAI 接口） |
| 后端 | FastAPI + SSE |
| 前端 | React 19 + Vite 8 + TypeScript + Tailwind CSS 4 |
| 依赖管理 | uv（后端）/ npm（前端） |
| 容器化 | Docker Compose |

## 项目结构

```text
medical-query-agent/
├── app/
│   ├── agent/            # LangGraph 图、状态、节点
│   ├── api/              # FastAPI 路由、依赖注入、生命周期
│   ├── clients/          # MySQL、Qdrant、ES、Embedding 客户端
│   ├── conf/             # 配置加载
│   ├── core/             # 日志、request_id 上下文
│   ├── entities/         # 业务数据对象
│   ├── models/           # SQLAlchemy ORM 模型
│   ├── prompt/           # Prompt 加载工具
│   ├── repositories/     # 数据访问层
│   ├── scripts/          # 运维脚本（建知识库 / 初始化演示库 / 探针）
│   └── services/         # 元数据构建服务、问数查询服务
├── conf/                 # app_config.yaml、meta_config.yaml
├── docker/               # Docker Compose、MySQL 初始化 SQL
├── frontend/             # React 前端
│   ├── src/
│   │   ├── components/   # 顶栏、气泡、回答卡、图表、折叠面板、告警条…
│   │   ├── hooks/        # useQuerySSE（流状态机）、useHistory、useTheme
│   │   └── lib/          # SSE 解析、文案映射、CSV 导出、口径占位
│   └── preview/          # 定稿静态稿（设计对照，不参与构建）
├── prompts/              # SQL 生成、修正、校验等 Prompt 模板
├── main.py               # FastAPI 入口
└── pyproject.toml
```

## 接口示例

> 下文统一用 `8010` 端口。默认端口是 `8000`，但本机 `8000` 常被其他进程占用
> （返回 404 JSON 而非本项目响应），起服务时显式 `--port 8010` 更省事。

### 健康检查

真实探活 MySQL / Qdrant / Elasticsearch / Embedding 四个依赖，供负载均衡判断是否摘流量。

```bash
curl -i http://127.0.0.1:8010/health
```

全部可用返回 `200`：

```json
{"status": "ok", "details": {"mysql": "ok", "qdrant": "ok", "elasticsearch": "ok", "embedding": "ok"}}
```

任一依赖异常返回 `503`，`details` 指明是谁挂了：

```json
{"status": "degraded", "details": {"mysql": "error: OperationalError: ...", "qdrant": "ok", "elasticsearch": "ok", "embedding": "ok"}}
```

响应头 `X-Request-ID` 会回显调用方传入的值（未传则生成 32 位 hex），用于串联该次请求的全部日志。

### 自然语言问数（SSE）

`POST /api/v1/query`，请求体 `{"query": "统计心内科上个月的门诊量"}`，响应 `text/event-stream`：
每个节点开始/结束各推一条 `progress`，最后推一条 `result` 或 `error`。

三种验证方式，按可靠性排序（**PowerShell 用户直接用第 1 种**）：

```bash
# 1) 项目自带探针：不经过 shell，不受引号/代码页影响，带到达时间戳 + 契约自检
python -m app.scripts.sse_probe "统计心内科上个月的门诊量"
python -m app.scripts.sse_probe --raw "统计心内科上个月的门诊量"   # 只看原始帧

# 2) bash / Git Bash / WSL：curl 的原生引号规则
curl -sN -X POST http://127.0.0.1:8010/api/v1/query \
  -H "Content-Type: application/json" \
  -H "X-Request-ID: demo-001" \
  -d '{"query":"统计心内科上个月的门诊量"}'
```

> PowerShell 5.1 直接照抄上面的 curl 会得到 422 `JSON decode error`，两个坑叠加：
> ① 参数里的双引号被吞掉，`{"query":...}` 到 curl 手上变成 `{query:...}`；
> ② 控制台代码页是 GBK(936)，中文按 GBK 字节发出，服务端按 UTF-8 解码失败。
> 正确写法二选一（`-N` 必须加，否则要等流结束才一次性显示）：

```powershell
$OutputEncoding = [Console]::OutputEncoding = [Text.Encoding]::UTF8   # 修 ②

# A. 双引号加反斜杠转义（整条命令写一行，别用反引号续行，避免二次转义）
curl.exe -sN -X POST http://127.0.0.1:8010/api/v1/query -H "Content-Type: application/json" -H "X-Request-ID: demo-001" -d '{\"query\":\"统计心内科上个月的门诊量\"}'

# B. 请求体写进 UTF-8(no BOM) 文件，最稳
[IO.File]::WriteAllText("$env:TEMP\body.json", '{"query":"统计心内科上个月的门诊量"}', (New-Object Text.UTF8Encoding($false)))
curl.exe -sN -X POST http://127.0.0.1:8010/api/v1/query -H "Content-Type: application/json" -H "X-Request-ID: demo-001" --data-binary "@$env:TEMP\body.json"
```

输出（`data` 是单行 JSON，下面折行只为阅读）：

```text
: ping                        <- 心跳注释帧：节点长时间无输出时每 15 秒一条

event: progress
data: {"request_id":"demo-001","node":"extract_keywords","status":"started","message":"抽取指标 / 维度 / 取值关键词"}

event: progress
data: {"request_id":"demo-001","node":"extract_keywords","status":"succeeded","message":"指标 1 / 维度 2 / 取值 1"}

event: progress
data: {"request_id":"demo-001","node":"generate_sql","status":"started","message":"生成 SQL"}

...

event: result
data: {"request_id":"demo-001","result":{"columns":["科室","门诊量"],"rows":[{"科室":"心血管内科","门诊量":3}],"row_count":1,"truncated":false}}
```

失败时终态换成 `error`（与 `result` 互斥，只会出现其一）：

```text
event: error
data: {"request_id":"demo-001","code":"timeout","message":"查询超时：已超过 60 秒，请缩小查询范围或稍后重试","node":null}
```

事件契约：

| 事件 | 何时发 | 关键字段 |
|------|--------|----------|
| `progress` | 每个节点开始、结束各一条 | `node`；`status` = `started` / `succeeded` / `retrying`（`fix_sql`）/ `failed`；`message` 是产出摘要 |
| `result` | 流程成功且拿到结果 | `result.columns` / `rows`（`list[dict]`）/ `row_count` / `truncated`；`warnings`（非致命提示，可能为空数组） |
| `error` | 流程失败或超时 | `code`（见下表）；`message`；`node` 有值表示节点级错误，流程级为 `null` |

### `result.warnings`：结果是不是"猜"出来的

流程能跑通、但结论需要打折扣时，不会伪装成正常结果，而是在 `result` 里带 `warnings`：

| 触发点 | 触发条件 | 提示内容 |
|--------|----------|----------|
| `recall_values` | 用户提到的取值在 ES 中一条都没召回（如「心电图室」） | `知识库中未找到「心电图室」，已尝试按名称近似匹配，结果可能不准确。` |
| `execute_sql` | 最终 SQL 用了 `LIKE '%x%'` 包含匹配 | `结果按「心电图」近似匹配得出，可能包含名称相近但不相关的记录。` |
| `validate_sql` | 生成 SQL 与 `meta_metric` 登记口径不一致 | `「门诊量」的计算方式与登记口径不一致（口径：按就诊人次统计，包含已退号记录），结果可能不准确，请核对后使用。` |

三条互不排斥，可能同时出现。**文案由后端直接下发业务人话**，前端只负责渲染与去重
（`lib/copy.ts` 不再做正则翻译——宽匹配会把带具体取值的整句替换掉）。

前端建议渲染在表格上方（黄色提示条）；`warnings` 为空数组时不必展示。

`error.code` 是稳定契约，前端按它分支，**不要匹配 `message` 文案**：

| `code` | 含义 | 建议前端行为 |
|--------|------|--------------|
| `timeout` | 超过 `server.sse_deadline_seconds` | 提示「缩小范围重试」，可原样重发 |
| `query_failed` | 图正常结束但 `state.error` 非空（生成/校验/执行失败） | 展示 message，允许用户改问法 |
| `no_result` | 图结束却没拿到 `result` 对象 | 按内部异常上报 |
| `internal_error` | 未预期异常（依赖不可用、服务端 bug） | 展示「服务异常」，带 `request_id` 上报 |

- 终态只发一条：`result` 与 `error` 互斥，收到任一即可结束渲染。
- 所有帧都带 `request_id`，与响应头 `X-Request-ID` 同源；日志里是同一个值。
- 流内异常不会断连：能定位到节点时先补一条 `progress/failed`，再发 `error`。
- 总时限 `server.sse_deadline_seconds`（默认 60 秒，超时发 `error` 后正常收尾）；
  心跳间隔 `server.sse_heartbeat_seconds`（默认 15 秒）。
- 交互式文档：<http://127.0.0.1:8010/docs>（"问数"分组 → `POST /api/v1/query`）。

启动服务：

```bash
uv run uvicorn main:app --host 0.0.0.0 --port 8000   # 入口是根目录 main.py
# 8000 被占用时换端口，注意同步改上面示例里的 URL
uv run uvicorn main:app --host 127.0.0.1 --port 8010
```

## 从零启动（换机器 / 重启后照这个走）

> 每一步都有验证命令，**上一步没通过不要往下走**。第 2 步最容易出问题——
> 容器没起、或者连错了 MySQL 端口，都会表现成「表不存在 / 查不到数据」。
>
> 第 1 步之前先 `cp .env.example .env`，填 `MYSQL_ROOT_PASSWORD` + `MEDQ_MYSQL__PASSWORD`
> （两处同值）和两个 LLM Key；容器与应用的 MySQL 口令必须一致，否则第 6 步会 `Access denied`。

| # | 做什么 | 命令 | 通过标准 |
|---|--------|------|----------|
| 1 | 起基础设施 | 先手动打开 Docker Desktop，等托盘图标变绿，再 `docker compose up -d` | `docker compose ps` 里 mysql / qdrant / elasticsearch / tei 全是 `Up` |
| 2 | 确认端口 | `docker compose ps --format "table {{.Name}}\t{{.Ports}}"` | 能看到 `3307->3306`、`6333->6333`、`9200->9200`、`8080->80` |
| 3 | 建元数据 + 知识库 | `python -m app.scripts.init_meta_db` → `python -m app.scripts.build_meta_kb` | 打印写入的 fields / metrics / values 条数，均不为 0 |
| 4 | 建审计表 | `python -m app.scripts.init_query_log` | 打印「审计表已就绪：query_log」 |
| 5 | 建演示业务表 | `python -m app.scripts.init_demo_dw` | 打印「演示业务表已就绪」，4 张表行数均不为 0 |
| 6 | 起后端 | `python -m uvicorn main:app --host 127.0.0.1 --port 8010` | `curl 127.0.0.1:8010/health` 返回 200 且四个依赖项均为 `ok`（注意是 `/health`，`/api/v1/health` 会 404） |
| 7 | 起前端 | `cd frontend && npm install && npm run dev` | 打开 <http://localhost:5173> 能提问 |

第 3、4、5 步在任何时候都可以用 `--check` 复查，不改数据：

```bash
python -m app.scripts.init_meta_db   --check  # 元数据三表行数
python -m app.scripts.init_query_log --check  # 审计表是否存在与行数
python -m app.scripts.init_demo_dw   --check  # 业务四表行数
```

### 三个必踩的坑

**① 演示数据库在 3307，不在 3306。**

`docker-compose.yml` 把容器 MySQL 映射到宿主机 **3307**（宿主机 3306 常被本机已装的 MySQL 占用）。
用 Navicat / DBeaver / 命令行查演示数据，必须连 **127.0.0.1:3307**，账号 `root` + `.env` 里的
`MYSQL_ROOT_PASSWORD`，库 `hospital_dw`。
连 3306 看到的是你本机那套 MySQL（可能也有个同名 `hospital_dw`，但里面没有本项目的业务表），
跟本项目的容器毫无关系。

**② 建表 SQL 只在「数据卷为空」时自动执行。**

`docker/mysql/init/*.sql` 挂在镜像的 `/docker-entrypoint-initdb.d/`，MySQL 官方镜像**只在数据目录为空**
的首次启动时执行它。数据卷已存在时，往里加脚本、改脚本都不会重跑。手动补：

```bash
# 方式一：直接灌 SQL（容器内读它自己的 MYSQL_ROOT_PASSWORD，与容器首启读的是同一份文件）
docker compose exec -T mysql sh -c 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" hospital_dw' \
  < docker/mysql/init/02_demo_dw.sql

# 方式二：用脚本（同一条路径，幂等，重复执行不翻倍）
python -m app.scripts.init_demo_dw
```

**③ Docker Desktop 没开 = 所有服务都不在。**

报 `failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine`
说明 Docker 引擎没起，不是 compose 配置错。先手动打开 Docker Desktop，等托盘图标变绿再执行命令。

> 文档里的 `python` 指项目虚拟环境。走 uv 时用 `uv run python -m …`；
> 已经建好 `.venv` 的话用 `./.venv/Scripts/python.exe -m …`（Windows）。

## 查询审计与口径校验

给已经跑起来的老库升级时，只需两条命令（都幂等，重复执行不翻倍）：

```bash
python -m app.scripts.init_query_log   # 建 query_log（容器 init 只跑一次，老卷不会自动建）
python -m app.scripts.init_meta_db     # 自动补 meta_metric.required_filters / forbidden_filters
```

**不需要重建向量库**：口径校验是拿 SQL 回查 MySQL 的实时口径，
而 `required_filters` / `forbidden_filters` 也不在 Qdrant 的 payload 里。

### 查询审计（`query_log`）

一次问数写一行，用于合规追溯、失败复盘与结果回放。

| 列 | 说明 |
|----|------|
| `request_id` | 唯一键，与日志、SSE 帧同源 |
| `question` / `final_sql` | 原始问题与最终执行的 SQL（含修正后版本） |
| `status` | `success` / `no_result` / `error` / `timeout` / `cancelled` |
| `error_code` | SSE 的 `error.code`，成功时为空 |
| `retry_count` | `fix_sql` 回环次数，判断「模型是不是总在改」 |
| `result_columns` / `row_count` / `rows_preview` | 列名、行数、**前 3 行**（敏感列已丢弃） |
| `warnings` | 下发给用户的告警原文 |
| `duration_ms` | 端到端耗时 |

```sql
-- 最近 20 次问数的成败与耗时
SELECT created_at, status, error_code, duration_ms, row_count, LEFT(question, 30) AS q
FROM query_log ORDER BY id DESC LIMIT 20;

-- 哪类错误最常见
SELECT error_code, COUNT(*) FROM query_log GROUP BY error_code ORDER BY 2 DESC;
```

三条设计约束：

- **不存全量结果**。`rows_preview` 只留 3 行，且 `patient_id` / `patient_name` / `id_card` /
  `phone` / `姓名` / `身份证` / `手机号` 命中即**整列丢弃**（不做掩码——`张*伟` 仍能对到人）。
- **后台写入**。客户端断开时 SSE 生成器处于 `GeneratorExit` 传播中，此处 `await` 会抛
  `RuntimeError: async generator ignored GeneratorExit`，因此改用 `create_task` + 任务引用集合。
- **失败不阻断**。审计写失败只记 WARNING，已经发出的响应不受影响。

### 口径校验

生成 SQL 后，用 `meta_metric` 的 `expression` / `required_filters` / `forbidden_filters`
比对一次。**只告警，不阻断**：判定结果只进 `warnings`，永不返回 `sql_valid=False`。
原因很实在——打回 `fix_sql` 要再花一次 LLM 调用，误判还会把原本正确的 SQL 改坏。

| 判定 | 含义 | 用户看到 |
|------|------|----------|
| `ok` | 函数 / 列 / DISTINCT 与口径一致，过滤条件满足 | 无 |
| `conflict` | 明确矛盾（`COUNT(*) AS 门诊量`，或违背「含退号」口径） | 「门诊量」的计算方式与登记口径不一致（口径：…） |
| `unverified` | 判不了（`CASE` 分支、必需过滤缺失） | 「门诊收入」的计算方式未能与登记口径自动核对（口径：…） |

**能力边界**（不假装能覆盖）：

- `COUNT(DISTINCT CASE WHEN ... END)` 与 `COUNT(DISTINCT visit_id)` 是否等价，字面判不了 → `unverified`；
- 谓词只做字面检测：`admission_date <> discharge_date` 这类等价写法抓不到，只会落到 `unverified`；
- 指标在 SQL 里既没列、也没出现别名时**完全静默**——否则一次查询会给 5 个没参与的指标各报一遍。

口径以 MySQL 为准（不是向量库快照），所以校验的是「当前生效口径」。开关在
`conf/meta_config.yaml` 的 `metric_rules.check_caliber`（默认 `true`），关掉后连元数据都不查。

## 本地基础设施（Docker Compose）

`docker-compose.yml` 在根目录，四个服务与 `.env` 一一对应（MySQL `root` + `.env` 里的
`MYSQL_ROOT_PASSWORD`，库 `hospital_dw`，宿主机端口 **3307**（容器内 3306，避开本机已装的
MySQL）、Qdrant `6333/6334`、ES `9200`（单节点、关闭安全认证）、TEI `8080` 跑
`BAAI/bge-large-zh-v1.5`）。

```bash
cp .env.example .env        # 至少补 LLM 的 base_url / api_key / model
docker compose up -d        # TEI 直接挂载本地模型目录，不会自己去下载

docker compose ps           # MySQL / ES 带 healthcheck，等待 healthy
curl http://127.0.0.1:8080/health   # TEI 就绪返回 200（body 为空是正常现象）
curl -s http://127.0.0.1:9200 | head
```

要点：

- `docker/mysql/init/01_meta_schema.sql` 挂在 `/docker-entrypoint-initdb.d/`，**只在数据卷为空时执行**。
  已有卷需要补建表时手动执行：
  `docker compose exec -T mysql sh -c 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" hospital_dw' \
    < docker/mysql/init/01_meta_schema.sql`
- 清空重来：`docker compose down -v`（删除全部数据卷，谨慎）。
- **TEI 镜像必须 `>= cpu-1.8.2`（当前锁 `cpu-1.9.4`）**。`cpu-1.7.x ~ 1.8.1` 的 Intel MKL
  链接是坏的，模型没有 ONNX 权重时 TEI 回退到 candle 后端，会在 `SGEMM` 处打印
  `Intel MKL ERROR: Parameter 13 was incorrect on entry to SGEMM` 然后 `exit 139`（SIGSEGV）
  无限重启；AMD 处理器上尤其必现。详见
  <https://github.com/huggingface/text-embeddings-inference/issues/636>。
- **模型必须本地挂载**：TEI 内置下载器（hf-hub）要求服务端返回 `Content-Range`，
  `hf-mirror.com` 等镜像站不返回该响应头，会直接报
  `Download failed: Header content-range is missing`。放到 `docker/models/bge-large-zh-v1.5/`
  即可（`pytorch_model.bin` 可用；有 `onnx/model.onnx` 时会优先走 ONNX Runtime 后端）。
- TEI 单请求的 `inputs` 条数上限由 `--max-client-batch-size 32` 决定，**必须与
  `conf/app_config.yaml` 的 `embedding.batch_size: 32` 保持一致**，超出直接返回 422。
  candle 后端还会把服务端并发批（`max_batch_requests`）压到 4，这只影响并发吞吐，不影响单请求批量。
- 脚本（`init_meta_db`、`build_meta_kb`、`run_nodes_demo` 非 mock）启动前跑 `assert_ready()`
  做占位符自检，按各自依赖范围校验；FastAPI 启动只探活四个客户端，**没有 LLM Key 也能起、`/health` 正常**。

国内网络拉不动 `ghcr.io` / `docker.elastic.co` 时，用镜像站拉取后打回原标签即可（compose 里不用改）：

```bash
docker pull ghcr.nju.edu.cn/huggingface/text-embeddings-inference:cpu-1.9.4
docker tag  ghcr.nju.edu.cn/huggingface/text-embeddings-inference:cpu-1.9.4 \
            ghcr.io/huggingface/text-embeddings-inference:cpu-1.9.4

docker pull elastic.m.daocloud.io/elasticsearch/elasticsearch:8.15.3
docker tag  elastic.m.daocloud.io/elasticsearch/elasticsearch:8.15.3 \
            docker.elastic.co/elasticsearch/elasticsearch:8.15.3
```

## 元数据知识库构建

问数的准确率取决于「元数据知识库」：MySQL 保存权威元数据，Qdrant 保存字段/指标向量，
Elasticsearch 保存字段取值的全文索引。三张表结构见 `docker/mysql/init/01_meta_schema.sql`，
与 `app/models/meta.py` 逐列一致（由测试保证）。

```bash
# 1) 建表 + 写入示例元数据（开发环境；唯一键冲突时更新，可重复执行）
python -m app.scripts.init_meta_db

# 2) 预览：只读 MySQL，打印将写入的 embedding 文本与 payload
python -m app.scripts.build_meta_kb --dry-run

# 3) 全量构建（默认删除并重建集合/索引，保证与 MySQL 完全一致）
python -m app.scripts.build_meta_kb

# 4) 增量覆盖（点 ID 确定性，重复执行幂等）
python -m app.scripts.build_meta_kb --no-recreate

# 5) 只看上下文拼装结果（只连 MySQL，不需要 Qdrant/ES/TEI/LLM）
python -m app.scripts.demo_build_context --inject-dirty

# 6) 建演示业务表 + demo 数据（validate_sql 要 EXPLAIN、节点 9 要真实数据）
python -m app.scripts.init_demo_dw            # 重复执行不翻倍，日期永远相对当天
python -m app.scripts.init_demo_dw --check    # 只看行数
```

## 端到端跑通问数流程（不启动 FastAPI）

`app/agent/graph.py` 把节点 1-9 连成一张 LangGraph 图：三路召回并行、`validate_sql`
后接条件边（通过 → 执行 / 失败 → 修正，最多 `agent.sql_loop.max_retries` 轮）。
脚本直接驱动编译后的图，便于逐段排查；API 层（`app/services/query_service.py`）
复用同一张图，额外负责 SSE 推送、心跳与总时限。

```bash
# 全假件离线自检：不连任何服务，验证接线、条件边、截断分支
python -m app.scripts.run_graph_demo --mock

# 打印图的节点与边（确认接线没漏）
python -m app.scripts.run_graph_demo --mock --show-graph

# 真实链路：需要 .env 配好 LLM，且四个容器在线、演示业务表已建
python -m app.scripts.run_graph_demo "统计心内科上个月的门诊量"

# 逐节点看中间产物（不走图调度，便于排查召回/上下文）
python -m app.scripts.run_nodes_demo "统计心内科上个月的门诊量"
```

脚本内的调用方式（API 层复用同一套）：

```python
from app.agent.graph import RECURSION_LIMIT, build_graph
from app.agent.state import initial_state

graph = build_graph(deps)          # deps: GraphDeps(fast_model/chat_model/embedder/qdrant/elasticsearch/mysql)
state = initial_state(request_id, "统计心内科上个月的门诊量", cfg.agent.sql_loop.max_retries)
out = await graph.ainvoke(state, {"recursion_limit": RECURSION_LIMIT})
out["result"].rows                 # list[dict]，已按 agent.max_result_rows 截断
```

退出码 0 表示 SQL 校验通过且执行成功（结果 0 行也算成功），1 表示生成/校验/执行失败。

索引里的 payload 契约（构建脚本写入、召回节点读取，两边必须一致）：

| 索引 | 关键字段 |
|------|----------|
| Qdrant `meta_fields` | `table`、`column`、`data_type`、`description` |
| Qdrant `meta_metrics` | `name`、`expression`、`caliber`、`unit`、`table` |
| ES `meta_values` | `field`、`value`、`alias` |

注意：`metric_rules.require_caliber` 为 `true` 时，没有填写口径的指标不会进入知识库。

## 前端（React 19 + Vite 8 + TypeScript + Tailwind 4）

`frontend/` 是独立的 npm 工程，与后端通过 Vite 代理联调：前端只请求相对路径
`/api/v1/query`，`vite.config.ts` 把它转发到 `http://127.0.0.1:8010`，
浏览器侧既没有跨域，也没有写死的主机名。

```bash
cd frontend
npm install          # 首次
npm run dev          # http://localhost:5173
```

端口 **5173**（被占用时 Vite 自动顺延到 5174，以终端输出为准）。**后端要先起在 8010**，
否则页面能打开、提问会报「请求失败」。

| 命令 | 作用 |
|------|------|
| `npm run dev` | 开发服务器 + HMR（5173） |
| `npm run typecheck` | `tsc --noEmit` |
| `npm run build` | 类型检查 + 生产构建到 `dist/` |
| `npm run preview` | 预览构建产物（4173） |
| `npm run test:e2e` | Puppeteer 驱动本机 Edge 跑真实链路验收（需前后端都在跑） |

`test:e2e` 覆盖：进度态 → 图表 → 折叠面板 → 口径面板无 SQL → 历史写入/填回/重问 →
主题切换 → 告警黄条 → 空结果 → 中途停止。截图落在 `frontend/e2e/shots/`（已 gitignore），
找不到 Edge 时用 `EDGE_PATH` 指定可执行文件。

调试开关都是 query 参数，不改代码：

| 参数 | 作用 |
|------|------|
| `?demo=1` | 脚本回放，不连后端，用来验收视觉与交互 |
| `?ask=统计上个月各科室门诊量` | 打开即自动提问，联调 / 截图用 |
| `?theme=dark` | 直接以深色模式打开 |

职责边界：

- `hooks/useQuerySSE.ts` 把 SSE 事件收敛成 `idle / streaming / done / error` 四态，支持中止
- 事件映射：`progress` → 阶段文案 + 骨架屏；`result.rows` → 条形图 + 明细表；
  `result.warnings` → 黄色提示条；`error.code` → 红色卡片（按 code 分支，不匹配文案）
- 会话历史存 `localStorage`（键 `medq.history.v1`，最多 20 条，同问题去重）。
  点条目 → 填回输入框并聚焦；条目右侧按钮 → 直接重问。只存问题与时间、不存结果——
  结果随时会变，重跑一次才可信
- 「查看数据口径」展示数据来源 / 统计口径 / 更新时间。后端 `result` 目前没有口径字段，
  现在是 `src/lib/caliber.ts` 的占位文案，页面上标了「口径示例」
- 导出走 CSV（带 BOM，Excel 打开中文不乱码）

改主题色只动 `src/index.css` 顶部的 `:root` 与 `html[data-theme="dark"]` 两组变量。
`frontend/preview/index.html` 是定稿时的静态对照稿，不参与构建、不随功能更新。

