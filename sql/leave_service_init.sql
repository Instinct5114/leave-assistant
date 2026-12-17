-- =====================================================================
-- 智能请假助手 leave-service 数据库初始化脚本
-- MySQL 8.0+ / InnoDB / utf8mb4
-- 特性：空库可直接执行，可重复执行（先删后建）
-- 执行：mysql -uroot -p < leave_service_init.sql
-- =====================================================================

CREATE DATABASE IF NOT EXISTS leave_service
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_0900_ai_ci;

USE leave_service;

SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS = 0;

DROP TABLE IF EXISTS leave_request_day;
DROP TABLE IF EXISTS leave_request;
DROP TABLE IF EXISTS idempotency_key;
DROP TABLE IF EXISTS leave_quota;
DROP TABLE IF EXISTS holiday;
DROP TABLE IF EXISTS employee;
DROP TABLE IF EXISTS department;

SET FOREIGN_KEY_CHECKS = 1;

-- ---------------------------------------------------------------------
-- 1. 部门
-- ---------------------------------------------------------------------
CREATE TABLE department (
  id          BIGINT       NOT NULL COMMENT '部门ID（沿用 employees.csv）',
  name        VARCHAR(50)  NOT NULL COMMENT '部门名称',
  created_at  DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  UNIQUE KEY uk_department_name (name)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT = '部门';

-- ---------------------------------------------------------------------
-- 2. 员工
--    manager_id 自关联：为空表示无直属主管（部门负责人），
--    isManager 不落库，由「是否存在 manager_id = 我」实时判定
-- ---------------------------------------------------------------------
CREATE TABLE employee (
  id               BIGINT       NOT NULL COMMENT '员工ID（沿用 employees.csv）',
  name             VARCHAR(50)  NOT NULL COMMENT '姓名',
  department_id    BIGINT       NOT NULL COMMENT '所属部门',
  manager_id       BIGINT       NULL     COMMENT '直属主管ID，NULL=无主管',
  hire_date        DATE         NOT NULL COMMENT '入职日期，年假折算依据',
  annual_base_days DECIMAL(4,1) NOT NULL COMMENT '年假基础额度（天）',
  token            VARCHAR(64)  NOT NULL COMMENT 'Bearer Token，与员工一一对应',
  created_at       DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at       DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  UNIQUE KEY uk_employee_token (token),
  KEY idx_employee_department (department_id),
  KEY idx_employee_manager (manager_id),
  CONSTRAINT fk_employee_department FOREIGN KEY (department_id) REFERENCES department (id),
  CONSTRAINT fk_employee_manager    FOREIGN KEY (manager_id)    REFERENCES employee (id),
  CONSTRAINT ck_employee_base_days  CHECK (annual_base_days >= 0)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT = '员工';

-- ---------------------------------------------------------------------
-- 3. 节假日 / 调休补班（holiday.csv 导入）
--    type = HOLIDAY 不计工作日；type = WORKDAY 计工作日（可能是周末）
-- ---------------------------------------------------------------------
CREATE TABLE holiday (
  id          BIGINT      NOT NULL AUTO_INCREMENT,
  work_date   DATE        NOT NULL COMMENT '日期（date 是保留字，故用 work_date）',
  type        VARCHAR(10) NOT NULL COMMENT 'HOLIDAY=放假 / WORKDAY=调休补班',
  name        VARCHAR(50) NULL     COMMENT '节假日名称',
  created_at  DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  UNIQUE KEY uk_holiday_date (work_date),
  CONSTRAINT ck_holiday_type CHECK (type IN ('HOLIDAY', 'WORKDAY'))
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT = '节假日与调休补班';

-- ---------------------------------------------------------------------
-- 4. 年假额度账（一人一年一行）
--    total 不落库：由 WorkdayCalculator.annualQuota(hire_date, base, year) 实时计算，
--                  保证「年假折算必须经过该组件」这条硬要求不被 SQL 绕过；
--    used / frozen 是唯一会变动的两个计数器，available = total - used - frozen
--    并发锚点：提交/审批时对该行 SELECT ... FOR UPDATE
-- ---------------------------------------------------------------------
CREATE TABLE leave_quota (
  id           BIGINT       NOT NULL AUTO_INCREMENT,
  employee_id  BIGINT       NOT NULL COMMENT '员工ID',
  year         SMALLINT     NOT NULL COMMENT '年份',
  used_days    DECIMAL(5,1) NOT NULL DEFAULT 0.0 COMMENT '已使用（审批通过的年假天数）',
  frozen_days  DECIMAL(5,1) NOT NULL DEFAULT 0.0 COMMENT '已冻结（待审批的年假天数）',
  created_at   DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at   DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  UNIQUE KEY uk_quota_emp_year (employee_id, year),
  CONSTRAINT fk_quota_employee FOREIGN KEY (employee_id) REFERENCES employee (id),
  CONSTRAINT ck_quota_used   CHECK (used_days   >= 0),
  CONSTRAINT ck_quota_frozen CHECK (frozen_days >= 0)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT = '年假额度账（已用/冻结）';

-- ---------------------------------------------------------------------
-- 5. 请假申请单
--    days 为提交时经 WorkdayCalculator 计算的天数快照（0.5 的整数倍），
--    审批与列表直接读取，避免节假日配置变更导致历史单据天数漂移
-- ---------------------------------------------------------------------
CREATE TABLE leave_request (
  id             BIGINT       NOT NULL AUTO_INCREMENT,
  employee_id    BIGINT       NOT NULL COMMENT '申请人',
  type           VARCHAR(10)  NOT NULL COMMENT 'ANNUAL=年假 / PERSONAL=事假',
  start_date     DATE         NOT NULL COMMENT '开始日期',
  start_half     VARCHAR(2)   NOT NULL COMMENT 'AM / PM',
  end_date       DATE         NOT NULL COMMENT '结束日期',
  end_half       VARCHAR(2)   NOT NULL COMMENT 'AM / PM',
  days           DECIMAL(5,1) NOT NULL COMMENT '实际请假天数（工作日，含半天）',
  status         VARCHAR(10)  NOT NULL DEFAULT 'PENDING' COMMENT 'PENDING/APPROVED/REJECTED',
  reason         VARCHAR(200) NOT NULL COMMENT '请假事由（员工自由填写，前端 maxlength=200）',
  reviewer_id    BIGINT       NULL     COMMENT '审批人（直属主管）',
  review_comment VARCHAR(200) NULL     COMMENT '审批意见',
  reviewed_at    DATETIME(3)  NULL     COMMENT '审批时间',
  created_at     DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '提交时间，列表倒序依据',
  updated_at     DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  -- 「我的申请」：按人 + 状态筛选 + 提交时间倒序分页
  KEY idx_request_emp_status_created (employee_id, status, created_at),
  -- 重叠校验：employee_id 等值 + status 过滤 + 区间相交
  KEY idx_request_emp_range (employee_id, status, start_date, end_date),
  -- 「待我审批」：先按 manager_id 找出下属，再按 (employee_id, status)
  KEY idx_request_status_created (status, created_at),
  KEY idx_request_reviewer (reviewer_id),
  CONSTRAINT fk_request_employee FOREIGN KEY (employee_id) REFERENCES employee (id),
  CONSTRAINT fk_request_reviewer FOREIGN KEY (reviewer_id) REFERENCES employee (id),
  CONSTRAINT ck_request_type   CHECK (type   IN ('ANNUAL', 'PERSONAL')),
  CONSTRAINT ck_request_half   CHECK (start_half IN ('AM', 'PM') AND end_half IN ('AM', 'PM')),
  CONSTRAINT ck_request_status CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
  CONSTRAINT ck_request_days   CHECK (days > 0),
  CONSTRAINT ck_request_reason CHECK (CHAR_LENGTH(TRIM(reason)) > 0),
  -- 开始不晚于结束；同一天时 PM->AM 视为非法（应为 0 天，不该提交）
  CONSTRAINT ck_request_range  CHECK (
    end_date > start_date
    OR (end_date = start_date AND (start_half = 'AM' OR end_half = 'PM'))
  )
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT = '请假申请单';

-- ---------------------------------------------------------------------
-- 6. 申请明细（逐个半天）
--    作用一：统计接口「半天算准、跨月只算落在该月内的部分」直接
--            SELECT ... WHERE work_date BETWEEN 月初 AND 月末 GROUP BY
--    作用二：重叠校验与明细展示可复用
--    写入时机：提交时在同一事务内生成，条数 = days * 2
-- ---------------------------------------------------------------------
CREATE TABLE leave_request_day (
  id          BIGINT      NOT NULL AUTO_INCREMENT,
  request_id  BIGINT      NOT NULL COMMENT '所属申请单',
  employee_id BIGINT      NOT NULL COMMENT '冗余，便于按人统计/校验',
  work_date   DATE        NOT NULL COMMENT '计入的日期',
  half        VARCHAR(2)  NOT NULL COMMENT 'AM / PM',
  PRIMARY KEY (id),
  UNIQUE KEY uk_day_request_date_half (request_id, work_date, half),
  KEY idx_day_employee_date (employee_id, work_date),
  KEY idx_day_date (work_date),
  CONSTRAINT fk_day_request  FOREIGN KEY (request_id)  REFERENCES leave_request (id) ON DELETE CASCADE,
  CONSTRAINT fk_day_employee FOREIGN KEY (employee_id) REFERENCES employee (id),
  CONSTRAINT ck_day_half CHECK (half IN ('AM', 'PM')),
  -- 同一员工的同一个半天只能出现在一条有效申请里（数据库层兜底防重叠）
  KEY idx_day_emp_date_half (employee_id, work_date, half)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT = '请假申请半天明细';

-- ---------------------------------------------------------------------
-- 7. 幂等键（规则 9）
--    same key + same body  -> 返回 request_id 对应的首次结果（200）
--    same key + diff body  -> 422 IDEMPOTENCY_CONFLICT
--    body_hash = 请求体规范化 JSON 的 SHA-256（hex，64 位）
-- ---------------------------------------------------------------------
CREATE TABLE idempotency_key (
  id          BIGINT      NOT NULL AUTO_INCREMENT,
  employee_id BIGINT      NOT NULL COMMENT '按用户隔离，不同用户可用相同 Key',
  idem_key    VARCHAR(64) NOT NULL COMMENT '请求头 Idempotency-Key',
  body_hash   CHAR(64)    NOT NULL COMMENT '请求体 SHA-256',
  request_id  BIGINT      NULL     COMMENT '首次提交生成的申请单ID（处理中暂为NULL）',
  created_at  DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  UNIQUE KEY uk_idem_emp_key (employee_id, idem_key),
  KEY idx_idem_request (request_id),
  CONSTRAINT fk_idem_employee FOREIGN KEY (employee_id) REFERENCES employee (id),
  CONSTRAINT fk_idem_request  FOREIGN KEY (request_id)  REFERENCES leave_request (id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT = '提交幂等键';

-- =====================================================================
-- 种子数据
-- =====================================================================

-- 部门（来自 employees.csv 的 department_id / department_name）
INSERT INTO department (id, name) VALUES
  (10, '研发部'),
  (20, '产品部');

-- 员工（来自 employees.csv，顺序保证 manager_id 外键可满足）
INSERT INTO employee (id, name, department_id, manager_id, hire_date, annual_base_days, token) VALUES
  (1,    '王海',   10, NULL, '2019-04-01', 15, 'tok-wanghai'),
  (2,    '张三',   10, 1,    '2023-03-01', 10, 'tok-zhangsan'),
  (3,    '李四',   10, 1,    '2026-07-15',  5, 'tok-lisi'),
  (4,    '王五',   10, 1,    '2024-01-01',  7, 'tok-wangwu'),
  (1001, '陈静',   20, NULL, '2020-09-01', 15, 'tok-chenjing'),
  (1002, '赵六',   20, 1001, '2022-05-10', 10, 'tok-zhaoliu'),
  (1003, '孙七',   20, 1001, '2026-01-01',  5, 'tok-sunqi'),
  (1004, '周八',   20, 1001, '2025-11-20',  5, 'tok-zhouba');

-- 节假日与调休补班（来自 holiday.csv，共 20 条）
INSERT INTO holiday (work_date, type, name) VALUES
  ('2026-01-01', 'HOLIDAY', '元旦'),
  ('2026-02-14', 'WORKDAY', '春节调休补班'),
  ('2026-02-16', 'HOLIDAY', '春节'),
  ('2026-02-17', 'HOLIDAY', '春节'),
  ('2026-02-18', 'HOLIDAY', '春节'),
  ('2026-02-19', 'HOLIDAY', '春节'),
  ('2026-02-20', 'HOLIDAY', '春节'),
  ('2026-02-28', 'WORKDAY', '春节调休补班'),
  ('2026-04-06', 'HOLIDAY', '清明节'),
  ('2026-05-01', 'HOLIDAY', '劳动节'),
  ('2026-06-19', 'HOLIDAY', '端午节'),
  ('2026-09-25', 'HOLIDAY', '中秋节'),
  ('2026-09-27', 'WORKDAY', '中秋调休补班'),
  ('2026-10-01', 'HOLIDAY', '国庆节'),
  ('2026-10-02', 'HOLIDAY', '国庆节'),
  ('2026-10-05', 'HOLIDAY', '国庆节'),
  ('2026-10-06', 'HOLIDAY', '国庆节'),
  ('2026-10-07', 'HOLIDAY', '国庆节'),
  ('2026-10-10', 'WORKDAY', '国庆调休补班'),
  ('2027-01-01', 'HOLIDAY', '元旦');

-- 年假额度账：为每位在职员工预建 2026 年一行，计数器归零。
-- 注意：这里不写总额度（总额度由 WorkdayCalculator 实时折算，避免在 SQL 里重复实现折算规则）
INSERT INTO leave_quota (employee_id, year, used_days, frozen_days)
SELECT e.id, 2026, 0.0, 0.0 FROM employee e;

-- =====================================================================
-- 自检 SQL（执行后应全部符合预期）
-- =====================================================================
-- 1) 表数量应为 7
-- SELECT COUNT(*) AS table_cnt FROM information_schema.tables
--   WHERE table_schema = 'leave_service';
-- 2) 员工 8 / 部门 2 / 节假日 20 / 额度账 8
-- SELECT (SELECT COUNT(*) FROM employee)     AS emp,
--        (SELECT COUNT(*) FROM department)   AS dept,
--        (SELECT COUNT(*) FROM holiday)      AS holiday,
--        (SELECT COUNT(*) FROM leave_quota)  AS quota;
-- 3) 部门主管判定（/api/me 的 isManager）
-- SELECT e.id, e.name, e.manager_id,
--        EXISTS(SELECT 1 FROM employee s WHERE s.manager_id = e.id) AS is_manager
--   FROM employee e ORDER BY e.id;
