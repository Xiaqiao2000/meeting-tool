"""r21 -> r22 schema fingerprints and repeatable DBA scripts for MySQL 8.0."""
from hashlib import sha256

MIGRATIONS = (
    "0024_incident_report_workflow",
    "0025_eventremediation_report_defaults",
    "0026_incident_system",
)
# Verified against a separate MySQL database migrated with the three Django migrations.
TARGET = {
    "omt_eventremediation": "aeb92371dfb443d130fee6bd88404ee946f90a543c36be900b050a9bae394454",
    "omt_incident": "dc4a1065d32239af79a7ab8cc1fc0d4df8b35aafa30a1fe7b74307e2b2099bac",
}
COLUMNS = {
    "omt_eventremediation": {
        "report_stage": "varchar(24) NOT NULL DEFAULT 'draft'",
        "report_data": "json NULL",
        "quality_review": "json NULL",
        "sre_group_review": "json NULL",
        "report_published_at": "datetime(6) NULL",
    },
    "omt_incident": {"system": "varchar(200) NOT NULL DEFAULT ''"},
}


def ddl(table, database, down=False):
    operations = [
        ("DROP COLUMN `%s`" % name if down else "ADD COLUMN `%s` %s" % (name, definition))
        for name, definition in COLUMNS[table].items()
    ]
    return f"ALTER TABLE `{database}`.`{table}`\n  " + ",\n  ".join(operations)


def schema_plan(base, database):
    return {
        "tables": {**base["tables"], **TARGET},
        "history": base["history"] + [["ops", name] for name in MIGRATIONS],
        "previous": {t: base["tables"][t] for t in TARGET},
        "add": {t: ddl(t, database) for t in TARGET},
        "migrations": list(MIGRATIONS),
    }


def fingerprint(rows):
    return sha256("|".join(f"{a}:{b}" for a, b in sorted(rows)).encode()).hexdigest()


def sql_literal(text):
    return "'" + text.replace("'", "''") + "'"


def conditional(condition, statement, fallback="DO 0"):
    return f"""SET @r22_stmt = IF({condition},
  {sql_literal(statement)}, {sql_literal(fallback)});
PREPARE r22_step FROM @r22_stmt;
EXECUTE r22_step;
DEALLOCATE PREPARE r22_step;
"""


def check(condition, reason):
    # A false condition must also disable all later changes if a DBA client
    # incorrectly continues after an error. PREPARE fails on the named marker.
    return f"SET @r22_ok = COALESCE(@r22_ok AND ({condition}), 0);\n" + conditional(
        "@r22_ok = 1", "DO 0", "R22_STOP_" + reason
    )


def dba_sql(base, shape, database, down=False):
    target = schema_plan(base, database)
    old = target["previous"]
    unchanged = fingerprint((t, h) for t, h in base["tables"].items() if t not in TARGET)
    before = fingerprint(base["history"])
    after = fingerprint(target["history"])
    lock = "omt.schema." + sha256(database.encode("ascii")).hexdigest()[:48]
    tag = ("仅在应用已回退到 r21 并停服、迁移至 0023 后执行。非空业务值将阻止删列。"
           if down else "仅扩展两张现有表。应用升级程序核对结构后登记 0024、0025、0026。")
    sql = f"""-- {tag}
-- 请先核对备份。使用独立连接选中 {database} 整份执行，遇错断开，禁止强制继续。
-- 需要 MySQL 8.0、utf8mb4，所有应用节点、采集任务和外部写入均应暂停。
SET @r22_ok = 0, @r22_locked = 0;
SET SESSION group_concat_max_len=1048576, lock_wait_timeout=15,
    sql_mode='STRICT_TRANS_TABLES,NO_ENGINE_SUBSTITUTION';
SET @r22_locked = GET_LOCK('{lock}', 5);
SET @r22_ok = COALESCE(@r22_locked = 1 AND BINARY DATABASE() = '{database}'
    AND @@character_set_database = 'utf8mb4' AND VERSION() LIKE '8.0.%', 0);
"""
    sql += check("1", "CHECK_DATABASE_VERSION_CHARSET_OR_LOCK")
    inspect = f"""
SET @r22_count = 0, @r22_unchanged = NULL, @r22_cases = NULL, @r22_events = NULL, @r22_history = NULL;
SELECT COUNT(*),
       SHA2(GROUP_CONCAT(IF(tbl NOT IN ('omt_eventremediation','omt_incident'),
           CONCAT(tbl, ':', signature), NULL) ORDER BY BINARY tbl SEPARATOR '|'),256),
       MAX(IF(BINARY tbl = 'omt_eventremediation', signature, NULL)),
       MAX(IF(BINARY tbl = 'omt_incident', signature, NULL))
INTO @r22_count, @r22_unchanged, @r22_cases, @r22_events
FROM (
{shape.strip()}
) r22_shapes WHERE LEFT(LOWER(tbl),4)='omt_';
SELECT SHA2(GROUP_CONCAT(CONCAT(app,':',name) ORDER BY BINARY app,BINARY name SEPARATOR '|'),256)
  INTO @r22_history FROM `{database}`.`omt_django_migrations`;
"""
    table_ok = f"""@r22_count = 44 AND @r22_unchanged = '{unchanged}'
    AND @r22_cases IN ('{old['omt_eventremediation']}', '{TARGET['omt_eventremediation']}')
    AND @r22_events IN ('{old['omt_incident']}', '{TARGET['omt_incident']}')"""
    ledger_ok = f"@r22_history = '{before}'"
    if not down:
        ledger_ok += f""" OR (@r22_history = '{after}' AND
    @r22_cases = '{TARGET['omt_eventremediation']}' AND @r22_events = '{TARGET['omt_incident']}')"""
    sql += inspect + check(table_ok, "CHECK_44_TABLES") + check(ledger_ok, "CHECK_MIGRATIONS")
    if down:
        sql += """
-- 两张表先同时查完再决定是否还原。保留已有的报告、评审、发布时间和所属系统。
SET @r22_empty_cases = 0, @r22_empty_events = 0;
"""
        checks = ["BINARY report_stage <> BINARY 'draft'", "report_published_at IS NOT NULL"]
        for field in ("report_data", "quality_review", "sre_group_review"):
            checks.append(f"({field} IS NOT NULL AND (JSON_TYPE({field}) <> 'OBJECT' OR JSON_LENGTH({field}) <> 0))")
        sql += conditional(
            f"@r22_ok AND @r22_cases = '{TARGET['omt_eventremediation']}'",
            f"SELECT NOT EXISTS(SELECT 1 FROM `{database}`.`omt_eventremediation` WHERE "
            + " OR\n  ".join(checks) + ") INTO @r22_empty_cases",
            "SET @r22_empty_cases = 1",
        )
        sql += conditional(
            f"@r22_ok AND @r22_events = '{TARGET['omt_incident']}'",
            f"SELECT NOT EXISTS(SELECT 1 FROM `{database}`.`omt_incident` WHERE OCTET_LENGTH(`system`) > 0) INTO @r22_empty_events",
            "SET @r22_empty_events = 1",
        )
        sql += check("@r22_empty_cases AND @r22_empty_events", "KEEP_R22_DATA")
    source, dest = (TARGET, old) if down else (old, TARGET)
    steps = [("omt_eventremediation", "@r22_cases"), ("omt_incident", "@r22_events")]
    for table, variable in (reversed(steps) if down else steps):
        sql += conditional(f"@r22_ok AND {variable} = '{source[table]}' AND IS_USED_LOCK('{lock}') = CONNECTION_ID()",
                           ddl(table, database, down))
    sql += inspect + check(f"""@r22_count = 44 AND @r22_unchanged = '{unchanged}'
    AND @r22_cases = '{dest['omt_eventremediation']}' AND @r22_events = '{dest['omt_incident']}'
    AND ({ledger_ok})""", "CHECK_FINAL_SCHEMA")
    sql += f"""SELECT IF(@r22_ok, '{"R21_SCHEMA_OK" if down else "R22_SCHEMA_OK"}', 'R22_STOP') AS result,
    RELEASE_LOCK('{lock}') AS lock_released;
"""
    return sql.encode("utf-8")
