"""Read the last stored Jira status for visible work items without contacting Jira."""
from django.db.models import F
from django.views.decorators.cache import never_cache

from .http import endpoint, positive_query_int, require
from .jira import linked_todos
from .remediation import visible_tasks


@never_cache
@endpoint("GET")
def statuses(request, data):
    params = request.GET
    require(not data and set(params) <= {"todo_ids", "task_ids"}
            and all(len(values) == 1 for _, values in params.lists()), "不支持的查询参数")
    todo_ids = params["todo_ids"].split(",", 100) if "todo_ids" in params else []
    task_ids = params["task_ids"].split(",", 100) if "task_ids" in params else []
    require(1 <= len(todo_ids) + len(task_ids) <= 100, "请选择 1 至 100 条待办")
    todo_ids = [positive_query_int(value, "todo_ids") for value in todo_ids]
    task_ids = [positive_query_int(value, "task_ids") for value in task_ids]

    # Use the worker's link filter so obsolete event-milestone keys cannot look current.
    todos = linked_todos().filter(pk__in=todo_ids).values(
        "id", "jira_key", "jira_status", "sync_state", "sync_error",
    )
    tasks = visible_tasks().filter(
        pk__in=task_ids, jira__jira_key__isnull=False,
    ).exclude(jira__jira_key="").values(
        "id", jira_key=F("jira__jira_key"), jira_status=F("jira__jira_status"),
        sync_state=F("jira__state"), sync_error=F("jira__detail"),
    )
    return {"todos": list(todos), "tasks": list(tasks)}
