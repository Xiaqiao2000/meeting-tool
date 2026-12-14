import os

from django.core.wsgi import get_wsgi_application
from ops.jira_create_api import create_url_configured

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.public_settings")
application = get_wsgi_application()

create_url_configured()
