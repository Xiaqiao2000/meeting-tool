from django.urls import path

from .public_web import frontend
from .urls import urlpatterns as api_patterns

urlpatterns = list(api_patterns) + [
    path(route, frontend)
    for route in (
        "", "index.html", "login", "workbench", "archives", "projects", "projects/<int:pk>",
        "projects/<int:pk>/timeline", "sprints", "todos", "work-summaries", "work-summaries/quarter", "quarterly",
        "models", "knowledge", "meetings", "meetings/new",
        "meetings/<int:pk>", "meetings/<int:pk>/minutes", "screen", "audit", "settings", "push",
    )
]
