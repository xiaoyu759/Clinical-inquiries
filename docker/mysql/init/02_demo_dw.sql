-- =============================================================================
-- 医数通 · 演示用业务表（业务库 hospital_dw）
-- -----------------------------------------------------------------------------
-- 用途：`validate_sql` 需要真实的 FROM/JOIN 目标才能 EXPLAIN；`execute_sql`
--       需要真实数据才能出结果。这四张表与 conf/meta_config.yaml 的白名单、
--       meta_field 里的元数据列一一对应。
--
-- 数据是**确定性 demo 数据**，不是生产数据：
--   - 4 个科室 × 上月/本月 × 3 条就诊，日期用 CURDATE() 表达式，永远相对「今天」；
--   - 每段先 DELETE 固定 ID 区间再 INSERT，脚本重复执行不会翻倍；
--   - 上月门诊量 = 每科室 3 人次，便于人工核对 SQL 结果。
--
-- 执行方式：容器首次启动自动执行（数据卷为空时），或
--          python -m app.scripts.init_demo_dw
-- =============================================================================

-- --- 门诊就诊明细 -------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dwd_outpatient_visit (
    visit_id    BIGINT       NOT NULL COMMENT '就诊流水号',
    patient_id  VARCHAR(64)  NOT NULL COMMENT '患者ID',
    dept_name   VARCHAR(64)  NOT NULL COMMENT '就诊科室名称',
    doctor_name VARCHAR(64)  NOT NULL COMMENT '出诊医生姓名',
    visit_date  DATE         NOT NULL COMMENT '就诊日期',
    visit_type  VARCHAR(32)  NOT NULL COMMENT '门诊类型（普通/专家/急诊）',
    total_fee   DECIMAL(12,2) NOT NULL DEFAULT 0.00 COMMENT '就诊总费用',
    is_refunded TINYINT      NOT NULL DEFAULT 0 COMMENT '是否退号（1 退号）',
    PRIMARY KEY (visit_id),
    KEY idx_dept_date (dept_name, visit_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='门诊就诊明细（demo）';

-- --- 科室月度运营汇总 ---------------------------------------------------------
CREATE TABLE IF NOT EXISTS dws_dept_monthly_ops (
    stat_month       VARCHAR(7)   NOT NULL COMMENT '统计月份（YYYY-MM）',
    dept_name        VARCHAR(64)  NOT NULL COMMENT '科室名称',
    outpatient_visits INT         NOT NULL DEFAULT 0 COMMENT '科室月度门诊人次',
    drug_revenue     DECIMAL(14,2) NOT NULL DEFAULT 0.00 COMMENT '科室月度药品收入',
    PRIMARY KEY (stat_month, dept_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='科室月度运营汇总（demo）';

-- --- 住院出院明细 -------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dwd_inpatient_discharge (
    discharge_id   BIGINT      NOT NULL COMMENT '出院流水号',
    dept_name      VARCHAR(64) NOT NULL COMMENT '出院科室名称',
    admit_date     DATE        NOT NULL COMMENT '入院日期',
    discharge_date DATE        NOT NULL COMMENT '出院日期',
    los_days       INT         NOT NULL COMMENT '住院天数（出院日期 - 入院日期）',
    PRIMARY KEY (discharge_id),
    KEY idx_discharge_date (discharge_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='住院出院明细（demo）';

-- --- 药品收入明细 -------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dwd_drug_revenue (
    drug_name   VARCHAR(128)  NOT NULL COMMENT '药品名称',
    dept_name   VARCHAR(64)   NOT NULL COMMENT '开单科室名称',
    sale_amount DECIMAL(14,2) NOT NULL DEFAULT 0.00 COMMENT '药品销售金额',
    stat_date   DATE          NOT NULL COMMENT '统计日期',
    PRIMARY KEY (stat_date, dept_name, drug_name),
    KEY idx_drug_dept (dept_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='药品收入明细（demo）';

-- =============================================================================
-- 种子数据（上月 / 本月各一套，日期相对 CURDATE()，永不失效）
-- =============================================================================

-- 门诊：心血管内科 / 呼吸内科 / 消化内科 / 儿科，各 3 条
DELETE FROM dwd_outpatient_visit WHERE visit_id BETWEEN 1001 AND 1099;
INSERT INTO dwd_outpatient_visit
    (visit_id, patient_id, dept_name, doctor_name, visit_date, visit_type, total_fee, is_refunded)
VALUES
    -- 上月
    (1001, 'P0001', '心血管内科', '张伟',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-05'), '普通门诊', 128.50, 0),
    (1002, 'P0002', '心血管内科', '张伟',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-12'), '专家门诊', 268.00, 0),
    (1003, 'P0003', '心血管内科', '李娜',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-20'), '普通门诊', 96.00,  0),
    (1004, 'P0004', '呼吸内科',   '王强',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-03'), '普通门诊', 118.00, 0),
    (1005, 'P0005', '呼吸内科',   '王强',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-15'), '普通门诊', 88.00,  0),
    (1006, 'P0006', '呼吸内科',   '赵敏',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-27'), '专家门诊', 218.00, 0),
    (1007, 'P0007', '消化内科',   '陈刚',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-08'), '普通门诊', 132.00, 0),
    (1008, 'P0008', '消化内科',   '陈刚',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-18'), '普通门诊', 76.00,  0),
    (1009, 'P0009', '消化内科',   '孙丽',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-25'), '急诊',     356.00, 0),
    (1010, 'P0010', '儿科',       '周涛',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-06'), '普通门诊', 68.00,  0),
    (1011, 'P0011', '儿科',       '周涛',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-16'), '专家门诊', 198.00, 0),
    (1012, 'P0012', '儿科',       '吴静',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-28'), '普通门诊', 58.00,  1),
    -- 本月（用于验证「上个月」的时间过滤确实生效）
    (1013, 'P0013', '心血管内科', '张伟',   DATE_FORMAT(CURDATE(), '%Y-%m-02'), '普通门诊', 108.00, 0),
    (1014, 'P0014', '心血管内科', '李娜',   DATE_FORMAT(CURDATE(), '%Y-%m-07'), '普通门诊', 92.00,  0),
    (1015, 'P0015', '心血管内科', '张伟',   DATE_FORMAT(CURDATE(), '%Y-%m-09'), '专家门诊', 248.00, 0),
    (1016, 'P0016', '呼吸内科',   '王强',   DATE_FORMAT(CURDATE(), '%Y-%m-04'), '普通门诊', 104.00, 0),
    (1017, 'P0017', '呼吸内科',   '赵敏',   DATE_FORMAT(CURDATE(), '%Y-%m-11'), '普通门诊', 86.00,  0),
    (1018, 'P0018', '呼吸内科',   '王强',   DATE_FORMAT(CURDATE(), '%Y-%m-13'), '专家门诊', 208.00, 0),
    (1019, 'P0019', '消化内科',   '陈刚',   DATE_FORMAT(CURDATE(), '%Y-%m-05'), '普通门诊', 124.00, 0),
    (1020, 'P0020', '消化内科',   '孙丽',   DATE_FORMAT(CURDATE(), '%Y-%m-10'), '普通门诊', 72.00,  0),
    (1021, 'P0021', '消化内科',   '陈刚',   DATE_FORMAT(CURDATE(), '%Y-%m-14'), '急诊',     318.00, 0),
    (1022, 'P0022', '儿科',       '周涛',   DATE_FORMAT(CURDATE(), '%Y-%m-03'), '普通门诊', 64.00,  0),
    (1023, 'P0023', '儿科',       '吴静',   DATE_FORMAT(CURDATE(), '%Y-%m-08'), '专家门诊', 188.00, 0),
    (1024, 'P0024', '儿科',       '周涛',   DATE_FORMAT(CURDATE(), '%Y-%m-12'), '普通门诊', 56.00,  0);

-- 科室月度汇总：与明细口径一致（每科室每月 3 人次）
DELETE FROM dws_dept_monthly_ops WHERE stat_month IN (
    DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m'),
    DATE_FORMAT(CURDATE(), '%Y-%m')
);
INSERT INTO dws_dept_monthly_ops (stat_month, dept_name, outpatient_visits, drug_revenue)
VALUES
    (DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m'), '心血管内科', 3, 18240.50),
    (DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m'), '呼吸内科',   3, 12180.00),
    (DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m'), '消化内科',   3,  9860.40),
    (DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m'), '儿科',       3,  6240.00),
    (DATE_FORMAT(CURDATE(), '%Y-%m'), '心血管内科', 3, 14120.00),
    (DATE_FORMAT(CURDATE(), '%Y-%m'), '呼吸内科',   3,  8420.60),
    (DATE_FORMAT(CURDATE(), '%Y-%m'), '消化内科',   3,  7130.20),
    (DATE_FORMAT(CURDATE(), '%Y-%m'), '儿科',       3,  5180.00);

-- 住院出院：上月每科室 1 例
DELETE FROM dwd_inpatient_discharge WHERE discharge_id BETWEEN 2001 AND 2099;
INSERT INTO dwd_inpatient_discharge
    (discharge_id, dept_name, admit_date, discharge_date, los_days)
VALUES
    (2001, '心血管内科', DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 2 MONTH), '%Y-%m-18'), DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-02'), 15),
    (2002, '呼吸内科',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-01'), DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-09'),  8),
    (2003, '消化内科',   DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-06'), DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-14'),  8),
    (2004, '儿科',       DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-22'), DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-25'),  3);

-- 药品收入：上月每科室 2 条
DELETE FROM dwd_drug_revenue WHERE stat_date >= DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-01')
                               AND stat_date <  DATE_FORMAT(CURDATE(), '%Y-%m-01');
INSERT INTO dwd_drug_revenue (drug_name, dept_name, sale_amount, stat_date)
VALUES
    ('阿托伐他汀钙片', '心血管内科', 8620.00, DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-10')),
    ('单硝酸异山梨酯', '心血管内科', 4210.50, DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-10')),
    ('布地奈德混悬液', '呼吸内科',   3980.00, DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-11')),
    ('盐酸氨溴索片',   '呼吸内科',   2260.80, DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-11')),
    ('奥美拉唑肠溶胶囊', '消化内科', 3120.40, DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-12')),
    ('铝碳酸镁咀嚼片',  '消化内科',  1740.60, DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-12')),
    ('小儿豉翘清热颗粒', '儿科',     2480.00, DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-13')),
    ('蒙脱石散',       '儿科',       1260.00, DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-13'));
