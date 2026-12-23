from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test.runner import DiscoverRunner


class IsolatedLogRunner(DiscoverRunner):
    def setup_databases(self, **kwargs):
        databases = super().setup_databases(**kwargs)
        # TransactionTestCase flushes data but keeps the migration history.
        # Restore the initial group from 0003 only inside a retained test DB.
        if self.keepdb:
            from .models import ProjectGroup

            for connection, original_name, primary in databases:
                if primary and connection.alias == "default" and connection.settings_dict["NAME"] != original_name:
                    ProjectGroup.objects.using(connection.alias).get_or_create(
                        name="事件维护", defaults={"kind": "events", "active": True},
                    )
        return databases

    def run_tests(self, *args, **kwargs):
        with (
            TemporaryDirectory() as directory,
            patch("ops.runtime_log.LOG_DIR", Path(directory)),
        ):
            return super().run_tests(*args, **kwargs)
