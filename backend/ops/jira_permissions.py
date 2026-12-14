"""Jira ownership is independent of local project and meeting management rights."""
import json
import os
from pathlib import Path

from .http import manager


def jira_account(username, *, gateway):
    config_path = os.environ.get("OPS_JIRA_CREATE_CONFIG" if gateway else "OPS_JIRA_CONFIG")
    if not config_path:
        return username
    try:
        mapping = json.loads(Path(config_path).read_text(encoding="utf-8")).get("assigneeAccounts", {})
        account = mapping.get(username, username)
    except (OSError, ValueError, AttributeError, TypeError):
        return ""
    return account.strip() if isinstance(account, str) else ""


def can_manage_jira(user, todo, project):
    if manager(user):
        return project.involves(user)
    if not todo.jira_key:
        return todo.assignee_id == user.pk
    account = linked_assignee(todo)
    return bool(account and account.casefold() == jira_account(user.username, gateway=todo.jira_gateway).casefold())


def linked_assignee(todo):
    # Only legacy SDK rows with neither field populated need the original assignment.
    if todo.jira_assignee_account or todo.jira_assignee_name or todo.jira_gateway or not todo.jira_key:
        return todo.jira_assignee_account
    if hasattr(todo, "sdk_assignee"):
        return todo.sdk_assignee or ""
    return (todo.jira_baseline.get("assignee") or {}).get("name") or ""
