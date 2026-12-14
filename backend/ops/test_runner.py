from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test.runner import DiscoverRunner


class IsolatedLogRunner(DiscoverRunner):
    def run_tests(self, *args, **kwargs):
        with (
            TemporaryDirectory() as directory,
            patch("ops.runtime_log.LOG_DIR", Path(directory)),
        ):
            return super().run_tests(*args, **kwargs)
