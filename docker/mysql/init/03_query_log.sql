-- =============================================================================
-- 查询审计表：一次问数 = 一行
--
-- 为什么要有这张表：
--   1. 合规追溯：医疗数据场景要能回答「谁、何时、问了什么、查了什么、返回了多少」；
--   2. 失败复盘：`error_code` + `retry_count` 是定位「模型哪类问题总是失败」的唯一依据；
--   3. 回放基础：`final_sql` 已落库，可重跑还原当时的口径与结果。
--
-- 刻意不存的东西：
--   - 结果全量行（体积不可控，且含患者信息）；只存过滤敏感列后的前 3 行；
--   - 召回候选、上下文全文（体积大、且能从 request_id 关联日志）。
--
-- 与 ORM 的对应关系：`app/models/audit.py` 的 QueryLog 是同一张表的另一种表述，
-- 列顺序必须一致，`tests/models/test_query_log.py` 会比对（不一致会红）。
-- =============================================================================

CREATE TABLE IF NOT EXISTS `query_log` (
    `id`              BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
    `request_id`      CHAR(32)     NOT NULL                COMMENT '与日志/SSE 帧一致的追踪号',
    `question`        VARCHAR(1000) NOT NULL               COMMENT '用户原始问题',
    `final_sql`       TEXT         NOT NULL                COMMENT '最终执行的 SQL（含修正后的版本）',
    `sql_valid`       TINYINT(1)   NOT NULL DEFAULT 0      COMMENT '是否通过规则校验与 EXPLAIN',
    `retry_count`     TINYINT      NOT NULL DEFAULT 0      COMMENT 'fix_sql 回环次数',
    `status`          VARCHAR(16)  NOT NULL                COMMENT 'success/no_result/error/timeout/cancelled',
    `error_code`      VARCHAR(32)  NOT NULL DEFAULT ''     COMMENT 'SSE error.code，成功时为空',
    `result_columns`  JSON         NULL                    COMMENT '结果列名（不含数据）',
    `row_count`       INT          NOT NULL DEFAULT 0      COMMENT '结果行数',
    `rows_preview`    JSON         NULL                    COMMENT '过滤敏感列后的前 3 行',
    `warnings`        JSON         NULL                    COMMENT '下发给用户的告警原文',
    `duration_ms`     INT          NOT NULL DEFAULT 0      COMMENT '端到端耗时',
    `created_at`      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uq_query_log_request_id` (`request_id`),
    KEY `ix_query_log_created_at` (`created_at`),
    KEY `ix_query_log_status` (`status`)
) ENGINE = InnoDB
  DEFAULT CHARSET = utf8mb4
  COLLATE = utf8mb4_unicode_ci
  COMMENT = '问数审计：一次问答一行，供追溯、复盘与回放';
