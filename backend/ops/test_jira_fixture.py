"""Local adapter configuration for queue tests whose Jira workers are mocked."""
import json
import os
from functools import wraps
from secrets import token_urlsafe
from tempfile import NamedTemporaryFile
from unittest.mock import patch


def with_local_jira(test):
    @wraps(test)
    def run(*args, **kwargs):
        with NamedTemporaryFile(mode="w", encoding="utf-8") as config:
            json.dump({"baseUrl": "http://localhost:1", "projectKey": "DEMO", "issueTypeId": "1",
                       "username": "synthetic", "password": token_urlsafe(18)}, config)
            config.flush()
            with patch.dict(os.environ, OPS_JIRA_CONFIG=config.name, OPS_JIRA_CREATE_CONFIG=""):
                return test(*args, **kwargs)
    return run
