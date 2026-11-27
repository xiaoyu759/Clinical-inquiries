-- =============================================================================
-- 医数通 · 元数据知识库表结构（权威 DDL）
-- -----------------------------------------------------------------------------
-- 用途：MySQL 里保存「权威结构化元数据」，是 Qdrant / ES 索引的唯一数据源。
--       知识库重建：uv run python -m app.scripts.build_meta_kb --recreate
--
-- 执行方式（任选其一）：
--   1) Docker Compose 首次启动自动执行（挂载到 /docker-entrypoint-initdb.d/）
--   2) 手动：mysql -u<user> -p <database> < docker/mysql/init/01_meta_schema.sql
--   3) 开发环境：python -m app.scripts.init_meta_db   （走 ORM create_all）
--
-- 约束：本文件与 app/models/meta.py 必须逐列一致，
--       tests/models/test_meta_schema.py 会解析本文件比对 ORM 定义。
-- 字符集：utf8mb4（医院/科室名含生僻字与外文缩写，utf8mb3 会存坏）
-- =============================================================================
-- 1. 创建数据库（如果不存在）
-- 如果你的库名不是 hospital_dw，请修改下面这行
CREATE DATABASE IF NOT EXISTS `hospital_dw`
    DEFAULT CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

-- 2. 切换到该数据库
USE `hospital_dw`;

-- --- 字段元数据：一行 = 一个「表.列」 -----------------------------------------
CREATE TABLE IF NOT EXISTS `meta_field` (
    `id`            BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
    `table_name`    VARCHAR(128) NOT NULL                COMMENT '所属表',
    `column_name`   VARCHAR(128) NOT NULL                COMMENT '列名',
    `data_type`     VARCHAR(64)  NOT NULL DEFAULT ''     COMMENT '数据类型',
    `description`   VARCHAR(512) NOT NULL DEFAULT ''     COMMENT '中文描述',
    `aliases`       VARCHAR(512) NOT NULL DEFAULT ''     COMMENT '别名，逗号/顿号/斜杠分隔',
    `is_dimension`  TINYINT(1)   NOT NULL DEFAULT 0      COMMENT '是否可作为分组维度',
    `status`        SMALLINT     NOT NULL DEFAULT 1      COMMENT '1 启用 / 0 停用',
    `created_at`    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    `updated_at`    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP
                                 ON UPDATE CURRENT_TIMESTAMP        COMMENT '更新时间',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uq_meta_field_table_column` (`table_name`, `column_name`),
    KEY `ix_meta_field_table_name` (`table_name`)
) ENGINE = InnoDB
  DEFAULT CHARSET = utf8mb4
  COLLATE = utf8mb4_unicode_ci
  COMMENT = '字段元数据（Qdrant meta_fields 的数据源）';

-- --- 指标口径：一行 = 一个业务指标 -------------------------------------------
CREATE TABLE IF NOT EXISTS `meta_metric` (
    `id`            BIGINT        NOT NULL AUTO_INCREMENT COMMENT '主键',
    `metric_name`   VARCHAR(128)  NOT NULL                COMMENT '指标名，如 门诊量',
    `expression`    VARCHAR(512)  NOT NULL DEFAULT ''     COMMENT '计算表达式，如 COUNT(DISTINCT visit_id)',
    `caliber`       VARCHAR(1024) NOT NULL DEFAULT ''     COMMENT '口径说明（业务定义）',
    `required_filters`  VARCHAR(512) NOT NULL DEFAULT ''  COMMENT '口径要求的筛选谓词，分号分隔',
    `forbidden_filters` VARCHAR(512) NOT NULL DEFAULT ''  COMMENT '口径禁止的筛选谓词，分号分隔',
    `unit`          VARCHAR(32)   NOT NULL DEFAULT ''     COMMENT '单位，如 人次',
    `table_name`    VARCHAR(128)  NOT NULL DEFAULT ''     COMMENT '主表',
    `aliases`       VARCHAR(512)  NOT NULL DEFAULT ''     COMMENT '别名，逗号/顿号/斜杠分隔',
    `status`        SMALLINT      NOT NULL DEFAULT 1      COMMENT '1 启用 / 0 停用',
    `created_at`    DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    `updated_at`    DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP
                                  ON UPDATE CURRENT_TIMESTAMP        COMMENT '更新时间',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uq_meta_metric_metric_name` (`metric_name`),
    KEY `ix_meta_metric_table_name` (`table_name`)
) ENGINE = InnoDB
  DEFAULT CHARSET = utf8mb4
  COLLATE = utf8mb4_unicode_ci
  COMMENT = '指标口径（Qdrant meta_metrics 的数据源）';

-- --- 字段取值：一行 = 一个「字段.真实取值」 -----------------------------------
-- field_name + field_value 唯一：重建知识库靠它保证幂等（重复执行不会翻倍）。
CREATE TABLE IF NOT EXISTS `meta_value` (
    `id`            BIGINT       NOT NULL AUTO_INCREMENT COMMENT '主键',
    `field_name`    VARCHAR(128) NOT NULL                COMMENT '字段名，如 dept_name',
    `field_value`   VARCHAR(255) NOT NULL                COMMENT '真实取值，如 心血管内科',
    `aliases`       VARCHAR(512) NOT NULL DEFAULT ''     COMMENT '别名，逗号/顿号/斜杠分隔',
    `table_name`    VARCHAR(128) NOT NULL DEFAULT ''     COMMENT '所属表',
    `status`        SMALLINT     NOT NULL DEFAULT 1      COMMENT '1 启用 / 0 停用',
    `created_at`    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    `updated_at`    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP
                                 ON UPDATE CURRENT_TIMESTAMP        COMMENT '更新时间',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uq_meta_value_field_value` (`field_name`, `field_value`),
    KEY `ix_meta_value_field_name` (`field_name`)
) ENGINE = InnoDB
  DEFAULT CHARSET = utf8mb4
  COLLATE = utf8mb4_unicode_ci
  COMMENT = '字段取值与别名（Elasticsearch meta_values 的数据源）';
