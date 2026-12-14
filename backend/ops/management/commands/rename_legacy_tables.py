from django.core.management.base import BaseCommand
from django.db import DEFAULT_DB_ALIAS, connections

from ops.schema_names import rename_plan, schema_lock


class Command(BaseCommand):
    help = "预检旧版数据库的 omt_ 表名变更，停写并备份后加 --apply 执行"

    def add_arguments(self, parser):
        parser.add_argument("--database", default=DEFAULT_DB_ALIAS, choices=tuple(connections))
        parser.add_argument("--apply", action="store_true", help="用一条 MySQL RENAME TABLE 执行所有改名")
        parser.add_argument("--reverse", action="store_true", help="恢复旧版表名")

    def handle(self, *args, **options):
        connection = connections[options["database"]]
        with schema_lock(connection) as cursor:
            pairs = rename_plan(connection, cursor, options["reverse"])
            if not pairs:
                self.stdout.write("无需改名")
                return
            clauses = []
            quote = connection.ops.quote_name
            for old, new in sorted(pairs.items()):
                self.stdout.write(f"{old} → {new}")
                clauses.append(f"{quote(old)} TO {quote(new)}")
            if options["apply"]:
                cursor.execute("RENAME TABLE " + ", ".join(clauses))
                self.stdout.write(f"已原子改名 {len(pairs)} 张表")
            else:
                self.stdout.write(f"预检通过，共 {len(pairs)} 张表；执行时加 --apply")
