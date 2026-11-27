# AGENTS.md

本文件定义本仓库中 AI Agent（含编码 Agent 与运行时问数 Agent）的任务边界、协作规则与流程登记。编码 Agent 同时遵循 `CLAUDE.md`。

## 一、运行时问数 Agent 流程登记

LangGraph 工作流节点如下，新增或修改节点必须在此登记。

| 顺序 | 节点名 | 职责 | 输入状态字段 | 输出状态字段 | Prompt |
|------|--------|------|-------------|-------------|--------|
| 1 | `extract_keywords` | 从问题抽取指标/维度/取值关键词 | `query` | `keywords` | `keyword_extract.txt` |
| 2 | `recall_fields` | Qdrant 召回字段 | `keywords` | `recalled_fields` | - |
| 3 | `recall_metrics` | Qdrant 召回指标 | `keywords` | `recalled_metrics` | - |
| 4 | `recall_values` | ES 召回字段取值；零命中的非时间取值写 `missing_values` + `warnings` | `keywords` | `recalled_values`, `missing_values`, `warnings` | - |
| 5 | `build_context` | 合并召回结果，按白名单/口径规则构建 schema 上下文；`missing_values` 非空时追加【取值告警】段（纯内存，不调模型） | `recalled_*`, `missing_values` | `context` | - |
| 6 | `generate_sql` | 基于上下文生成 SQL | `query`, `context` | `sql` | `sql_generate.txt` |
| 7 | `validate_sql` | 规则检查 + 真实 EXPLAIN + 口径比对（纯确定性，不调模型） | `sql`, `context`, `recalled_metrics` | `sql_valid`, `error`, `warnings`(仅追加) | - |
| 8 | `fix_sql` | 根据错误修正 SQL | `sql`, `error`, `context` | `sql` | `sql_fix.txt` |
| 9 | `execute_sql` | 执行查询（仅限已校验通过的 SQL，按 `agent.max_result_rows` 截断） | `sql`, `sql_valid` | `result`, `error` | - |

流程规则：

- 节点 2/3/4 可并行执行，由 LangGraph 并行分支调度。
- 节点 7 校验失败进入节点 8，修正后回到节点 7，最多重试 2 次，超过则终止并返回 `error`。重试计数只存在于 `state["sql_loop"]`（`retry_count` / `max_retries`，初值取 `app_config.agent.sql_loop.max_retries`），**不得**提升为顶层状态字段。
- 节点 9 只执行 SELECT，执行前必须经过节点 7 校验通过。
- 每个节点通过 SSE 推送 `progress` 消息，消息体包含 `request_id`、`node`、`status`、`message`；`request_id` 与日志 `ContextVar` 同源，用于把同一次问数的进度/错误/结果事件串联起来。

流程规则补充：

- 全局状态唯一来源为 `app/agent/state.py` 的 `AgentState`，节点只返回状态增量。
- 回溯类计数（如校验/修正次数）一律放子结构 `sql_loop`，通过 reducer 合并，不得污染顶层状态。
- `request_id` 是顶层字段，SSE 的 `progress`、`error`、`result` 三类消息体均须携带。
- `build_context` 不调用 LLM：只按 `meta_config.whitelist`（含 `exclude_prefixes`）过滤表、按 `metric_rules.require_caliber` 过滤无口径指标，输出【表信息】【字段信息】【指标口径】【枚举取值】四段的固定格式文本。上下文里出现的任何 `表.列` 都必须来自召回结果，禁止在节点内补充元数据。
- `validate_sql` 不调用 LLM，顺序固定为：非空 -> 只读闸门（`assert_readonly_sql`）-> FROM/JOIN 表白名单 -> `表.列` 必须在上下文【字段信息】内 -> `EXPLAIN`。规则不过就不碰数据库；校验失败走 `fix_sql`，回环上限见 `state["sql_loop"]`。
- `EXPLAIN` 通过后追加**口径比对**（`app/agent/nodes/_caliber.py`）：只写 `warnings`，**永不**把 `sql_valid` 置 False。三态 `ok / conflict / unverified`，判不了的一律 `unverified`，不冒充冲突。口径回查 MySQL（实时），不用向量库快照；指标没在 SQL 里出现则完全静默。
- `recall_fields` 在检测到时间意图（`meta_config.time.relative_terms` 或月份/日期类字）时会额外补一路「时间轴」召回并合并去重——时间列在纯维度/指标召回里排名靠后，漏掉它模型只能回「元数据缺失」。
- `execute_sql` 只执行 `sql_valid is True` 的语句（节点内再判一次，防止绕过图直接调节点）；行数上限取 `agent.max_result_rows`，命中时 `result.truncated=True` 且只返回前 N 行；仓储异常（越权/语法/超时）统一翻译成 `error`，`result` 保持空结构，前端无须判空。
- 图装配集中在 `app/agent/graph.py`，外部依赖经 `GraphDeps` 注入（图模块不创建任何客户端）；条件边**只有一处**——`validate_sql` 之后，出口为 `execute_sql` / `fix_sql` / 结束，回环上限判定只读 `state["sql_loop"]`。
- 推理型模型的思维链计入 `max_tokens`：`llm.fast.max_tokens` 压到 512 时，关键词抽取会出现「思维链吃满、正文为空」（`finish_reason=length`）。节点遇到该情况必须写 `error` 而不是静默返回空关键词，否则只会看到下游的「上下文为空」。
- 接口层契约（`POST /api/v1/query`，实现在 `app/services/query_service.py`）：节点 `on_chain_start` → `progress/started`（`fix_sql` 用 `retrying`）；节点 `on_chain_end` → `progress/succeeded`（`message` 为产出摘要）；图结束时**只发一条**终态——有 `error` 发 `error`，否则发 `result`。流内异常必须先补 `progress/failed`（能定位到节点时）再发 `error`，**不得**让异常冒到 ASGI 层导致断连。
- 节点归属不得靠事件顺序猜：并行召回时用异常上的 `During task with name '<节点>'`（LangGraph 的 `add_note`）或「唯一未收尾节点」定位，避免把失败算到已经成功的节点头上。
- 路由层只做 HTTP（请求体校验、`request_id`、`StreamingResponse`），图编排、事件翻译、心跳与 `server.sse_deadline_seconds` 总时限都在服务层；`SSE` 帧一律经 `app/core/sse.py` 构造。
- `error` 帧必须带 `code`（`timeout` / `query_failed` / `no_result` / `internal_error`，常量在 `app/core/sse.py`）。前端按 `code` 分支，不得匹配 `message` 文案——文案会改、会本地化，`code` 才是稳定契约。
- **能跑通但结论要打折扣时，走 `warnings` 而不是假装正常**：`AgentState["warnings"]`（`operator.add` reducer）由节点追加，`result` 事件原样透传。现有两个来源：`recall_values`（取值在 ES 里零召回）、`execute_sql`（SQL 用了 `LIKE '%x%'`）。判定取值缺失**只看该关键词的 ES 命中数**，不要事后拿关键词和召回值做子串匹配——「心内科」不是「心血管内科」的子串（差一个「管」字），别名命中会被误判成满屏假告警；时间表达（上个月）必须排除，它由时间条件处理。
- 验证 SSE 接口优先用 `python -m app.scripts.sse_probe`：PowerShell 5.1 调 `curl.exe` 会吞掉参数里的双引号（`{"query":...}` → `{query:...}`，报 `JSON decode error`），且控制台代码页是 GBK，中文按 GBK 字节发出会被 UTF-8 解码失败。必须用 curl 时走「UTF-8 无 BOM 文件 + `--data-binary @file`」。

## 二、编码 Agent 协作规则

### 任务领取

- 每次只处理一个明确任务，任务来源为用户指令或 `README.md` 中的待办。
- 开始前先读 `CLAUDE.md` 和本文件，确认技术栈与目录职责。
- 涉及新增 LangGraph 节点时，先更新本文件流程表，再写代码。

### 变更范围

- 改 Prompt：只动 `prompts/` 下对应文件，同步更新 `prompts/CHANGELOG.md`。
- 改节点逻辑：动 `app/agent/nodes/`，同步检查 `app/agent/graph.py` 的状态字段。
- 改数据访问：动 `app/repositories/`，不要在 service 或 node 中直接写 SQL/ES/Qdrant 查询。
- 改接口：动 `app/api/`，同步更新 `README.md` 接口示例。
- 改元数据模型：动 `app/models/` 和 `docker/mysql/` 初始化 SQL，同步更新 `conf/meta_config.yaml`。

### 禁止事项

- 禁止在节点函数中内联长 Prompt 字符串。
- 禁止绕过 `validate_sql` 直接执行 SQL。
- 禁止在 `app/agent/` 中直接创建数据库/ES/Qdrant 客户端，客户端统一由 `app/clients/` 在 lifespan 管理。
- 禁止提交含真实 API Key 的 `.env`。
- 禁止删除或弱化 SQL 安全约束来让测试通过。

### 交付标准

- 代码通过 `uv run ruff check .` 和 `uv run pytest`。
- 新增节点有对应测试，覆盖正常路径和校验失败路径。
- 修改 Prompt 后，用至少 3 条样例问题手动验证 SQL 生成结果。
- 更新受影响的文档：`README.md`、本文件流程表、`prompts/CHANGELOG.md`。

## 三、样例问题回归集

修改 Prompt 或节点后，用以下问题做回归验证：

1. 统计心内科上个月的门诊量
2. 按科室统计本季度的药品收入占比
3. 查询平均住院日最长的前 5 个科室
4. 对比今年和去年同期的出院人次
5. 哪些医生的门诊量超过 500 人次

每条问题需记录：是否生成 SQL、是否通过校验、执行是否成功、结果是否符合口径。

## 四、扩展登记

计划中但未实现的扩展能力，在此登记，实现后移入 `README.md` 能力列表：

- 用户登录与角色权限
- 多租户隔离
- SQL 安全审计与执行白名单
- 查询缓存与限流
- 系统化评测集与自动化回归
- 多轮追问与会话记忆
