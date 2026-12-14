from django.apps import apps
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from ops.apps import PREFIX
from ops.relations import check_existing_references
from ops.schema_names import RECORDER, guard_migrate, schema_lock


class Command(BaseCommand):
    help = "检查数据库中会议工具的表范围，只初始化 omt_ 表和本地应急管理员"
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--plan", action="store_true", help="只读核对目标库和表范围，列出本次初始化计划")

    def handle(self, *args, **options):
        output = {"stdout": self.stdout, "stderr": self.stderr, "verbosity": options["verbosity"]}
        call_command("check", databases=[connection.alias], **output)
        with schema_lock(connection) as cursor:
            tables = guard_migrate(connection, cursor)
            owned = {name for name in tables if name.startswith(PREFIX)}
            target = {RECORDER} | {model._meta.db_table for model in apps.get_models(include_auto_created=True)}
            if not all(name.startswith(PREFIX) for name in target):
                raise CommandError("应用表名超出 omt_ 范围，请检查安装版本")
            if owned:
                executor = MigrationExecutor(connection)
                if executor.migration_plan(executor.loader.graph.leaf_nodes()):
                    raise CommandError("已有 omt_ 表的迁移尚未完成，请人工核对迁移历史与表结构后再部署")
                if not connection.features.supports_foreign_keys:
                    check_existing_references(connection, cursor)
            action = "复用" if owned else "创建"
            if not connection.features.supports_foreign_keys:
                self.stdout.write("表关系由应用维护，本次建表不创建物理外键。")
            self.stdout.write(
                f"数据库 {connection.settings_dict['NAME']}：将{action} {len(target)} 张会议工具表；"
                f"当前账号可见其他表或视图 {len(tables) - len(owned)} 个。"
            )
            if options["plan"]:
                self.stdout.write("会议工具表：" + "、".join(sorted(target)))
                return
            # migrate takes the same reentrant MySQL lock on this connection.
            # Keep the outer lock through enrollment so a second installer sees its result.
            call_command("migrate", interactive=False, **output)
            call_command("setup_local_admin", if_missing=True, **output)
