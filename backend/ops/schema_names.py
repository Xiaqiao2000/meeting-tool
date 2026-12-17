"""Coordinate physical table names with Django's logical migration history."""
from contextlib import contextmanager
from hashlib import sha256

from django.apps import apps
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.db.migrations.loader import MigrationLoader

from .apps import PREFIX


RECORDER = "omt_django_migrations"
OLD_RECORDER = "django_migrations"


def legacy_name(name):
    suffix = name.removeprefix(PREFIX)
    return suffix if suffix.startswith(("auth_", "django_")) else "ops_" + suffix


@contextmanager
def schema_lock(connection):
    # All releases using this namespace share a lock even on the very first
    # migrate, before a recorder exists. MySQL DDL commits don't release it.
    with connection.cursor() as cursor:
        cursor.execute("SELECT DATABASE()")
        database = cursor.fetchone()[0]
        key = "omt.schema." + sha256(database.encode()).hexdigest()[:48]
        cursor.execute("SELECT GET_LOCK(%s, 30)", [key])
        if cursor.fetchone()[0] != 1:
            raise CommandError("数据库中另有结构变更正在执行，请稍后重试")
        try:
            yield cursor
        finally:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [key])
            cursor.fetchone()


def table_engines(cursor):
    cursor.execute("SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()")
    return dict(cursor.fetchall())


def expected_names(cursor, connection, recorder):
    # Never guess which Django auth/session tables a partial or shared database owns.
    try:
        cursor.execute("SELECT app, name FROM " + connection.ops.quote_name(recorder))
        applied = set(cursor.fetchall())
    except DatabaseError as error:
        raise CommandError(f"{recorder} 不是可读取的 Django 迁移记录表") from error
    loader = MigrationLoader(None)
    if applied - loader.graph.nodes.keys():
        raise CommandError("迁移记录含其他应用或未知版本，请核实库的归属及代码版本")
    if any(parent.key not in applied for key in applied for parent in loader.graph.node_map[key].parents):
        raise CommandError("迁移记录缺少前置版本，请先核实数据库")
    state = loader.project_state(nodes=sorted(applied))
    return {RECORDER} | {
        model._meta.db_table for model in state.apps.get_models(include_auto_created=True)
        if model._meta.managed and not model._meta.proxy
    }


def has_legacy_application(cursor, tables):
    if any(legacy_name(m._meta.db_table) in tables for m in apps.get_app_config("ops").get_models(include_auto_created=True)):
        return True
    if OLD_RECORDER in tables:
        # Framework tables alone can belong to a different Django site using this database.
        cursor.execute(
            "SELECT PRIVILEGES FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = 'app'", [OLD_RECORDER]
        )
        column = cursor.fetchone()
        # A shared site's recorder can be visible through REFERENCES alone.
        # Inspect its app labels only when the connected user may read them.
        if not column or "select" not in column[0].lower().split(","):
            return False
        cursor.execute("SELECT 1 FROM django_migrations WHERE app = %s LIMIT 1", ["ops"])
        return cursor.fetchone() is not None
    return False


def check_layout(actual, expected):
    if actual == expected:
        return
    missing = "、".join(sorted(expected - actual)) or "无"
    extra = "、".join(sorted(actual - expected)) or "无"
    raise CommandError(f"实际表与迁移历史不一致，缺少 {missing}，多出 {extra}。请核实后重试")


def guard_migrate(connection, cursor):
    if connection.features.supports_foreign_keys:
        raise CommandError("数据库迁移必须使用应用维护关联的驱动，禁止创建物理外键。")
    tables = table_engines(cursor)
    if has_legacy_application(cursor, tables):
        raise CommandError("检测到旧版 OPS 表或同名对象，请核实归属；确认是本工具旧库后按手册执行只读改名预检")
    if any(name.lower().startswith(PREFIX) and name != name.lower() for name in tables):
        raise CommandError("数据库已有大小写不同的 omt_ 同名空间对象，请先核实表名冲突")
    current = {t for t in tables if t.startswith(PREFIX)}
    if current:
        if any(tables[t] != "InnoDB" for t in current):
            raise CommandError("omt_ 范围内含视图或非 InnoDB 表，请核实对象归属")
        if RECORDER not in current:
            raise CommandError("已有 omt_ 表但缺少对应迁移历史，请核实表名碰撞")
        expected = expected_names(cursor, connection, RECORDER)
        # A crash between MySQL CREATE and recording 0022 leaves committed tables.
        # Admit only our tagged tables, then 0022 rechecks columns, keys and FK mode.
        extra = current - expected
        if extra and extra <= {"omt_writingpolicy", "omt_writingreport"}:
            cursor.execute("SELECT 1 FROM omt_django_migrations WHERE app='ops' AND name='0021_work_reporting'")
            if cursor.fetchone():
                cursor.execute("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                               "AND TABLE_COMMENT='ops.0022_writing_documents'")
                expected |= extra.intersection(name for name, in cursor.fetchall())
        check_layout(current, expected)
        cursor.execute(
            "SELECT TABLE_NAME FROM information_schema.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA = DATABASE() AND LEFT(TABLE_NAME, 4) = %s "
            "AND REFERENCED_TABLE_NAME IS NOT NULL LIMIT 1", [PREFIX],
        )
        if cursor.fetchone():
            raise CommandError("已有会议工具表包含物理外键。请核对数据库版本和表归属，未修改约束。")
    check_shared_objects(cursor)
    return tables


def check_shared_objects(cursor):
    # MySQL foreign-key and CHECK names can collide across tables in one schema.
    cursor.execute(
        "SELECT TABLE_NAME, CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA = DATABASE() AND CONSTRAINT_TYPE IN ('FOREIGN KEY', 'CHECK') "
        "AND LEFT(LOWER(CONSTRAINT_NAME), 4) = %s AND LEFT(LOWER(TABLE_NAME), 4) <> %s LIMIT 1",
        [PREFIX, PREFIX],
    )
    collision = cursor.fetchone()
    if collision:
        raise CommandError(f"其他业务表 {collision[0]} 占用 omt_ 约束名 {collision[1]}，请 DBA 核对")
    cursor.execute(
        "SELECT TABLE_NAME, REFERENCED_TABLE_NAME FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE REFERENCED_TABLE_NAME IS NOT NULL "
        "AND (TABLE_SCHEMA = DATABASE() OR REFERENCED_TABLE_SCHEMA = DATABASE()) "
        "AND ((TABLE_SCHEMA = DATABASE() AND LEFT(LOWER(TABLE_NAME), 4) = %s) <> "
        "(REFERENCED_TABLE_SCHEMA = DATABASE() AND LEFT(LOWER(REFERENCED_TABLE_NAME), 4) = %s)) LIMIT 1",
        [PREFIX, PREFIX],
    )
    edge = cursor.fetchone()
    if edge:
        raise CommandError(f"检测到跨越 omt_ 范围的外键 {edge[0]} → {edge[1]}，请 DBA 核对")
    cursor.execute(
        "SELECT EVENT_OBJECT_TABLE, TRIGGER_NAME FROM information_schema.TRIGGERS "
        "WHERE EVENT_OBJECT_SCHEMA = DATABASE() AND LEFT(LOWER(EVENT_OBJECT_TABLE), 4) = %s LIMIT 1",
        [PREFIX],
    )
    trigger = cursor.fetchone()
    if trigger:
        raise CommandError(f"会议工具表 {trigger[0]} 上存在触发器 {trigger[1]}，请 DBA 核对其影响范围")


def rename_plan(connection, cursor, reverse):
    tables = table_engines(cursor)
    current = {t for t in tables if t.startswith(PREFIX)}
    legacy = has_legacy_application(cursor, tables)
    if current and legacy:
        raise CommandError("新旧 OPS 表同时存在，已停止，请核实表名碰撞")
    if not current and not legacy:
        return {}
    source_recorder = RECORDER if current else OLD_RECORDER
    if source_recorder not in tables:
        raise CommandError("已有应用表但缺少迁移记录，已停止")
    expected = expected_names(cursor, connection, source_recorder)
    if current:
        check_layout(current, expected)
    else:
        installed = {legacy_name(t) for t in expected}
        known = {legacy_name(m._meta.db_table) for m in apps.get_models(include_auto_created=True)} | {OLD_RECORDER}
        check_layout(tables.keys() & known, installed)
    if not any(legacy_name(t).startswith("ops_") for t in expected):
        raise CommandError("迁移记录中没有可核验的 OPS 业务表")
    if reverse != bool(current):
        return {}  # Already in the requested naming scheme.
    pairs = {t: legacy_name(t) for t in expected} if reverse else {legacy_name(t): t for t in expected}
    if tables.keys() & set(pairs.values()):
        raise CommandError("目标表名已被占用，已停止")
    if any(tables[t] != "InnoDB" for t in pairs):
        raise CommandError("只有所有源表均为 InnoDB 时才支持原子改名")
    cursor.execute(
        "SELECT TABLE_SCHEMA, TABLE_NAME, REFERENCED_TABLE_SCHEMA, REFERENCED_TABLE_NAME, DATABASE() "
        "FROM information_schema.KEY_COLUMN_USAGE WHERE REFERENCED_TABLE_NAME IS NOT NULL "
        "AND (TABLE_SCHEMA = DATABASE() OR REFERENCED_TABLE_SCHEMA = DATABASE())"
    )
    for schema, table, ref_schema, ref_table, database in cursor.fetchall():
        if (schema == database and table in pairs) != (ref_schema == database and ref_table in pairs):
            raise CommandError("业务表与本次改名范围外的表存在外键，请先由 DBA 核实")
    return pairs
