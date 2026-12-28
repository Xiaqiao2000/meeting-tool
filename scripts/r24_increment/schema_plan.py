"""r23 (0026) -> r24 (0028) schema plan and repeatable MySQL 8.0 DBA scripts."""
from hashlib import sha256

MIGRATIONS = (
    "0027_project_sprint",
    "0028_project_sprint_scope",
)

EXPECTED_TABLE_COUNT = 44
# The r23 ledger is unchanged from the original r22 schema.json.
BASE_HISTORY = (
    ("auth", "0001_initial"),
    ("auth", "0002_alter_permission_name_max_length"),
    ("auth", "0003_alter_user_email_max_length"),
    ("auth", "0004_alter_user_username_opts"),
    ("auth", "0005_alter_user_last_login_null"),
    ("auth", "0006_require_contenttypes_0002"),
    ("auth", "0007_alter_validators_add_error_messages"),
    ("auth", "0008_alter_user_username_max_length"),
    ("auth", "0009_alter_user_last_name_max_length"),
    ("auth", "0010_alter_group_name_max_length"),
    ("auth", "0011_update_proxy_permissions"),
    ("auth", "0012_alter_user_first_name_max_length"),
    ("contenttypes", "0001_initial"),
    ("contenttypes", "0002_remove_content_type_name"),
    ("ops", "0001_initial"),
    ("ops", "0002_audit_after_audit_before_audit_result_and_more"),
    ("ops", "0003_project_events"),
    ("ops", "0004_jira_gateway_status"),
    ("ops", "0005_meeting_void_and_minutes_revisions"),
    ("ops", "0006_period_report_version"),
    ("ops", "0007_project_workflows"),
    ("ops", "0008_event_remediation"),
    ("ops", "0009_meeting_deletion"),
    ("ops", "0010_remediation_jira"),
    ("ops", "0011_summary_push"),
    ("ops", "0012_backfill_event_owners"),
    ("ops", "0013_project_notes_and_overdue_push"),
    ("ops", "0014_project_note_attachments"),
    ("ops", "0015_person_overdue_reminder"),
    ("ops", "0016_quarterly_history"),
    ("ops", "0017_note_knowledge"),
    ("ops", "0018_backfill_work_history"),
    ("ops", "0019_runtime_status"),
    ("ops", "0020_conclusion_links"),
    ("ops", "0021_work_reporting"),
    ("ops", "0022_writing_documents"),
    ("ops", "0023_schedule_baseline"),
    ("ops", "0024_incident_report_workflow"),
    ("ops", "0025_eventremediation_report_defaults"),
    ("ops", "0026_incident_system"),
    ("sessions", "0001_initial"),
)
BASE_MIGRATION_COUNT = len(BASE_HISTORY)
TARGET_MIGRATION_COUNT = BASE_MIGRATION_COUNT + len(MIGRATIONS)

# Exact column definitions on omt_project introduced by 0027 & 0028 (zero physical FKs, zero new tables).
COLUMNS = {
    "omt_project": {
        "sprint_active": "tinyint(1) NOT NULL DEFAULT 0",
        "sprint_target_date": "date NULL",
        "sprint_scope": "json NULL",
    }
}

COLUMN_EXPECTATIONS = {
    "omt_project": {
        "sprint_active": {"data_type": "tinyint", "is_nullable": "NO", "default": "0"},
        "sprint_target_date": {"data_type": "date", "is_nullable": "YES", "default": None},
        "sprint_scope": {"data_type": "json", "is_nullable": "YES", "default": None},
    }
}


def ddl(table="omt_project", down=False):
    if down:
        operations = [f"DROP COLUMN `{name}`" for name in reversed(list(COLUMNS[table].keys()))]
    else:
        operations = [f"ADD COLUMN `{name}` {definition}" for name, definition in COLUMNS[table].items()]
    return f"ALTER TABLE `{table}`\n  " + ",\n  ".join(operations)


def schema_plan():
    return {
        "base_history": BASE_HISTORY,
        "base_migration_count": BASE_MIGRATION_COUNT,
        "target_migration_count": TARGET_MIGRATION_COUNT,
        "expected_table_count": EXPECTED_TABLE_COUNT,
        "migrations": list(MIGRATIONS),
        "table": "omt_project",
        "columns": COLUMN_EXPECTATIONS["omt_project"],
        "add": {"omt_project": ddl("omt_project", down=False)},
        "drop": {"omt_project": ddl("omt_project", down=True)},
    }


def _sql_literal(text):
    return "'" + text.replace("'", "''") + "'"


def _conditional(condition, statement, fallback="DO 0"):
    return (
        f"SET @r24_stmt = IF({condition},\n"
        f"  {_sql_literal(statement)}, {_sql_literal(fallback)});\n"
        f"PREPARE r24_step FROM @r24_stmt;\n"
        f"EXECUTE r24_step;\n"
        f"DEALLOCATE PREPARE r24_step;\n"
    )


def _check(condition, reason):
    return (
        f"SET @r24_ok = COALESCE(@r24_ok AND ({condition}), 0);\n"
        + _conditional("@r24_ok = 1", "DO 0", "R24_STOP_" + reason)
    )


def dba_sql(down=False):
    """Generate repeatable, lock-guarded MySQL 8.0 DDL SQL using active DATABASE()."""
    header = (
        "-- r24 可选物理回滚 SQL：仅在应用已回退到 r23 并停服、迁移已回到 0026 后执行。\n"
        "-- 若 omt_project 中已有任意冲刺开关、目标日或冲刺范围数据，脚本将自动拦截并禁止删列。\n"
        if down
        else "-- r24 增量升级 SQL：仅在 omt_project 新增 3 个兼容字段（零新表、零物理外键）。\n"
             "-- SQL 只变更表结构；0027/0028 迁移记录由一键升级脚本在核对结构后统一登记。\n"
    )
    sql = header + (
        "-- 执行前请先核对数据库备份。使用独立连接选中生产库整份执行，遇错即停，禁止强制继续。\n"
        "-- 环境要求：MySQL 8.0、库默认字符集 utf8mb4，且已暂停应用节点与外部写入。\n"
        "SET @r24_ok = 0, @r24_locked = 0, @r24_db = DATABASE();\n"
        "SET SESSION group_concat_max_len=1048576, lock_wait_timeout=15,\n"
        "    sql_mode='STRICT_TRANS_TABLES,NO_ENGINE_SUBSTITUTION';\n"
        "SET @r24_lock_name = CONCAT('omt.schema.', LEFT(SHA2(COALESCE(@r24_db, ''), 256), 48));\n"
        "SET @r24_locked = IF(@r24_db IS NOT NULL AND @r24_db <> '', GET_LOCK(@r24_lock_name, 5), 0);\n"
        "SET @r24_ok = COALESCE(@r24_locked = 1 AND @r24_db IS NOT NULL AND @r24_db <> ''\n"
        "    AND @@character_set_database = 'utf8mb4' AND VERSION() LIKE '8.0.%', 0);\n"
    )
    sql += _check("1", "CHECK_DATABASE_VERSION_CHARSET_OR_LOCK")

    base_digest = sha256("|".join(f"{a}:{n}" for a, n in BASE_HISTORY).encode()).hexdigest()
    inspect = """
SET @r24_tables = 0, @r24_fks = 0, @r24_mig_total = 0, @r24_ops_0026 = 0, @r24_ops_0027 = 0, @r24_ops_0028 = 0;
SET @r24_col_any = 0, @r24_col_valid = 0, @r24_history = NULL;
SELECT COUNT(*) INTO @r24_tables
  FROM information_schema.TABLES
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' AND LEFT(LOWER(TABLE_NAME), 4) = 'omt_';
SELECT COUNT(*) INTO @r24_fks
  FROM information_schema.KEY_COLUMN_USAGE
  WHERE TABLE_SCHEMA = DATABASE() AND LEFT(LOWER(TABLE_NAME), 4) = 'omt_' AND REFERENCED_TABLE_NAME IS NOT NULL;
SELECT SHA2(GROUP_CONCAT(CONCAT(app, ':', name) ORDER BY BINARY app, BINARY name SEPARATOR '|'), 256)
  INTO @r24_history FROM `omt_django_migrations`
  WHERE NOT (BINARY app = 'ops' AND BINARY name IN ('0027_project_sprint', '0028_project_sprint_scope'));

SELECT COUNT(*),
       SUM(app = 'ops' AND name = '0026_incident_system'),
       SUM(app = 'ops' AND name = '0027_project_sprint'),
       SUM(app = 'ops' AND name = '0028_project_sprint_scope')
  INTO @r24_mig_total, @r24_ops_0026, @r24_ops_0027, @r24_ops_0028
  FROM `omt_django_migrations`;
SELECT COUNT(*),
       SUM(
         (COLUMN_NAME = 'sprint_active' AND DATA_TYPE = 'tinyint' AND IS_NULLABLE = 'NO' AND COLUMN_DEFAULT = '0')
         OR (COLUMN_NAME = 'sprint_target_date' AND DATA_TYPE = 'date' AND IS_NULLABLE = 'YES' AND COLUMN_DEFAULT IS NULL)
         OR (COLUMN_NAME = 'sprint_scope' AND DATA_TYPE = 'json' AND IS_NULLABLE = 'YES' AND COLUMN_DEFAULT IS NULL)
       )
  INTO @r24_col_any, @r24_col_valid
  FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'omt_project'
    AND COLUMN_NAME IN ('sprint_active', 'sprint_target_date', 'sprint_scope');
"""
    inspect += _check(f"@r24_history = '{base_digest}'", "CHECK_MIGRATION_HISTORY")
    sql += inspect
    sql += _check(f"@r24_tables = {EXPECTED_TABLE_COUNT} AND @r24_fks = 0", "CHECK_44_TABLES_AND_NO_FK")
    sql += _check("(@r24_col_any = 0) OR (@r24_col_any = 3 AND @r24_col_valid = 3)", "CHECK_PROJECT_COLUMNS")

    if down:
        sql += _check(
            f"@r24_mig_total = {BASE_MIGRATION_COUNT} AND @r24_ops_0026 = 1 "
            "AND @r24_ops_0027 = 0 AND @r24_ops_0028 = 0",
            "CHECK_MIGRATIONS_ROLLBACK_FIRST",
        )
        sql += "\n-- 删除前必须确认 omt_project 无任何 r24 冲刺业务数据，防止误删。\nSET @r24_empty = 0;\n"
        sql += _conditional(
            "@r24_ok AND @r24_col_any = 3",
            "SELECT NOT EXISTS(SELECT 1 FROM `omt_project` WHERE sprint_active <> 0 "
            "OR sprint_target_date IS NOT NULL "
            "OR (sprint_scope IS NOT NULL AND (JSON_TYPE(sprint_scope) <> 'OBJECT' OR JSON_LENGTH(sprint_scope) <> 0))) "
            "INTO @r24_empty",
            "SET @r24_empty = 1",
        )
        sql += _check("@r24_empty = 1", "KEEP_R24_DATA")
        sql += _conditional(
            "@r24_ok AND @r24_col_any = 3 AND IS_USED_LOCK(@r24_lock_name) = CONNECTION_ID()",
            ddl("omt_project", down=True),
        )
        sql += inspect
        sql += _check(
            f"@r24_tables = {EXPECTED_TABLE_COUNT} AND @r24_fks = 0 AND @r24_col_any = 0 "
            f"AND @r24_mig_total = {BASE_MIGRATION_COUNT} AND @r24_ops_0026 = 1 "
            "AND @r24_ops_0027 = 0 AND @r24_ops_0028 = 0",
            "CHECK_FINAL_SCHEMA",
        )
        result_tag = "R23_SCHEMA_OK"
    else:
        ledger_ok = (
            f"(@r24_mig_total = {BASE_MIGRATION_COUNT} AND @r24_ops_0026 = 1 "
            "AND @r24_ops_0027 = 0 AND @r24_ops_0028 = 0) "
            f"OR (@r24_mig_total = {TARGET_MIGRATION_COUNT} AND @r24_ops_0026 = 1 "
            "AND @r24_ops_0027 = 1 AND @r24_ops_0028 = 1 AND @r24_col_any = 3 AND @r24_col_valid = 3)"
        )
        sql += _check(ledger_ok, "CHECK_MIGRATIONS")
        sql += _conditional(
            "@r24_ok AND @r24_col_any = 0 AND IS_USED_LOCK(@r24_lock_name) = CONNECTION_ID()",
            ddl("omt_project", down=False),
        )
        sql += inspect
        sql += _check(
            f"@r24_tables = {EXPECTED_TABLE_COUNT} AND @r24_fks = 0 "
            "AND @r24_col_any = 3 AND @r24_col_valid = 3",
            "CHECK_FINAL_SCHEMA",
        )
        result_tag = "R24_SCHEMA_OK"

    sql += (
        f"SELECT IF(@r24_ok, '{result_tag}', 'R24_STOP') AS result,\n"
        "    RELEASE_LOCK(@r24_lock_name) AS lock_released;\n"
    )
    return sql.encode("utf-8")


def plan_digest():
    return sha256(dba_sql(False) + dba_sql(True)).hexdigest()
