from config.loopback import LOOPBACK_V4, LOOPBACK_V6
import os

SECRET_KEY = os.environ["OPS_SECRET_KEY"]
DEBUG = False
ALLOWED_HOSTS = ["localhost", LOOPBACK_V4, f"[{LOOPBACK_V6}]"]
ROOT_URLCONF = "config.urls"
OPS_FEEDBACK_URL = os.environ.get("OPS_FEEDBACK_URL", "").strip()
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "ops",
]
MIDDLEWARE = [
    "ops.request_log.RequestLog",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
DATABASES = {
    "default": {
        "ENGINE": ("config.mysql_relations" if os.environ.get("OPS_DB_APPLICATION_RELATIONS") == "true"
                   else "mysql.connector.django"),
        "NAME": os.environ["OPS_DB_NAME"],
        "USER": os.environ["OPS_DB_USER"],
        "PASSWORD": os.environ["OPS_DB_PASSWORD"],
        "HOST": os.environ.get("OPS_DB_HOST", LOOPBACK_V4),
        "PORT": os.environ.get("OPS_DB_PORT", "3306"),
        "OPTIONS": {
            "charset": "utf8mb4",
            "use_pure": True,
            "isolation_level": "repeatable read",
        },
    }
}
AUTH_USER_MODEL = "ops.Person"
TIME_ZONE = "Asia/Shanghai"
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
SESSION_COOKIE_AGE = 8 * 60 * 60
CSRF_FAILURE_VIEW = "ops.http.csrf_failure"
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"silent": {"class": "logging.NullHandler"}},
    # RequestLog writes sanitized server failures once, after the response is known.
    "loggers": {"django.request": {"handlers": ["silent"], "propagate": False}},
}

# Local passwords are an explicit option for an isolated development database.
OPS_AUTH_MODE = os.environ.get("OPS_AUTH_MODE", "ad")
if OPS_AUTH_MODE == "local":
    AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.ModelBackend"]
elif OPS_AUTH_MODE == "ad":
    AUTHENTICATION_BACKENDS = ["ops.authentication.DomainBackend"]
else:
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("OPS_AUTH_MODE 必须是 ad 或 local")
