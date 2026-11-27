# Prompt 变更记录

按 CLAUDE.md 约定：修改 `prompts/*.txt` 必须在此登记变更原因。

## 2026-11-24 · keyword_extract.txt（v1）

- 新增：`extract_keywords` 节点的关键词抽取 Prompt。
- 定义三类关键词（metric / dimension / value）与 JSON 输出契约，
  契约与 `app/agent/state.py::Keywords` 字段一一对应。
- 明确「保持原词、不换算日期、不编造指标」三条约束，避免下游召回被同义词污染。
- 要求输出可被 `json.loads` 直接解析，配合节点的去围栏逻辑做双重容错。

## 2026-11-24 · sql_generate.txt（v1）

- 新增：`generate_sql` 节点的 SQL 生成 Prompt，接收 `{query}` 与 `{context}`。
- 强制「只输出一个 ```sql 代码块」，代码块外禁止任何解释——节点用正则提取，
  模型多说一句话就会提取失败并写 `state["error"]`。
- 把 `build_context` 的四段上下文当作唯一可用 schema：禁止编造表/列，指标按口径，
  取值优先用枚举真实值（心内科 -> 心血管内科），避免模型自由发挥。
- 时间一律用 MySQL 表达式（CURDATE/DATE_SUB），不回填具体日期，与
  `meta_config.time.relative_terms` 的意图一致。
- 元数据确实不足时要求返回单行 `SELECT '元数据缺失' AS 说明`，
  让 `validate_sql` 能正常走通而不是拿到空串。

## 2026-11-26 · sql_fix.txt（v1）

- 新增：`fix_sql` 节点的 SQL 修正 Prompt，接收 `{sql}`、`{error}`、`{context}`。
- 把 `validate_sql` 的失败原文（白名单表 / 未知列 / EXPLAIN 报错）整段喂给模型，
  要求**只修这一处**，不换问题、不加业务逻辑——否则每轮回环都会跑偏一点。
- 仍然复用 `sql_generate` 的输出契约（唯一 ```sql 代码块），节点用同一个
  `extract_sql` 解析，格式失败按原样记日志。
- 回环次数不在 Prompt 里表达：上限由 `state["sql_loop"]` 控制，到顶直接终止，不烧 token。
