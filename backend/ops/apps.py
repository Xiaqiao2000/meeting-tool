from django.apps import AppConfig
from django.db.models.signals import class_prepared


PREFIX = "omt_"


def prefixed_name(name):
    if name.startswith(PREFIX):
        return name
    return PREFIX + name.removeprefix("ops_")


def assign_table_name(sender, **kwargs):
    opts = sender._meta
    if opts.app_label in {"ops", "auth", "contenttypes", "sessions", "migrations"}:
        opts.db_table = prefixed_name(opts.db_table)


class OpsConfig(AppConfig):
    name = "ops"

    def __init__(self, app_name, app_module):
        super().__init__(app_name, app_module)
        # Connect before models are imported. The same convention must apply to
        # migration-state models, automatic through tables and MigrationRecorder.
        class_prepared.connect(assign_table_name, dispatch_uid="ops.table_names")

    def ready(self):
        from django.conf import settings

        if settings.DATABASES["default"]["ENGINE"] == "config.mysql_relations":
            from .relations import register_checks

            register_checks()
