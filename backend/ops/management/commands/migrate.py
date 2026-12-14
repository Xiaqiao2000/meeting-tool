from django.core.management.commands.migrate import Command as DjangoMigrate
from django.db import connections

from ops.schema_names import guard_migrate, schema_lock


class Command(DjangoMigrate):
    def handle(self, *args, **options):
        connection = connections[options["database"]]
        with schema_lock(connection) as cursor:
            guard_migrate(connection, cursor)
            return super().handle(*args, **options)
