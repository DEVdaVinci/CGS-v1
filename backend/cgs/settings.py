import os
from pathlib import Path


SECRET_KEY = os.environ["CGS_SECRET_KEY"]
DEBUG = os.environ.get("CGS_DEBUG") == "1"
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "rest_framework",
    "cgs.accounts",
    "cgs.worlds",
    "cgs.authoring",
]

MIDDLEWARE = [
    "cgs.performance.PerformanceMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "cgs.urls"
WSGI_APPLICATION = "cgs.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("CGS_DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("CGS_DB_PORT", "5432"),
        "NAME": os.environ.get("CGS_DB_NAME", "cgs"),
        "USER": os.environ.get("CGS_DB_USER", "cgs"),
        "PASSWORD": os.environ["CGS_DB_PASSWORD"],
    }
}

AUTH_USER_MODEL = "accounts.Account"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]
CSRF_FAILURE_VIEW = "cgs.api.csrf_failure"
REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "EXCEPTION_HANDLER": "cgs.api.handle_api_exception",
}

USE_TZ = True
TIME_ZONE = "UTC"
STATIC_URL = "/static/"
FRONTEND_BUILD_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"
STATICFILES_DIRS = [("cgs", FRONTEND_BUILD_DIR)] if FRONTEND_BUILD_DIR.is_dir() else []
MEDIA_ROOT = Path(os.environ.get("CGS_MEDIA_ROOT", Path(__file__).resolve().parents[1] / "media"))
AUTHORING_CREDENTIAL_ROOT = Path(os.environ.get("CGS_AUTHORING_CREDENTIAL_ROOT", Path(__file__).resolve().parents[1] / "authoring-credentials"))
AUTHORING_LOOPBACK_ORIGIN = os.environ.get("CGS_AUTHORING_LOOPBACK_ORIGIN", "http://127.0.0.1:8000")
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"repair_query": {"()": "cgs.request_logging.RedactRepairQuery"}},
    "formatters": {"django.server": {"()": "django.utils.log.ServerFormatter", "format": "[{server_time}] {message}", "style": "{"}},
    "handlers": {"django.server": {"level": "INFO", "class": "logging.StreamHandler", "formatter": "django.server", "filters": ["repair_query"]}},
    "loggers": {"django.server": {"handlers": ["django.server"], "level": "INFO", "propagate": False}},
}

CGS_PERFORMANCE_LOG = os.environ.get("CGS_PERFORMANCE_LOG", "0") == "1"
CGS_PERFORMANCE_BUILD = os.environ.get("CGS_PERFORMANCE_BUILD", "local")[:80]
CGS_PERFORMANCE_ENVIRONMENT = os.environ.get("CGS_PERFORMANCE_ENVIRONMENT", "local")[:80]

# Initial analysis-process trial profile; new jobs pin these server values.
WIKI_RULE_WORK_MEMORY_BYTES = int(os.environ.get("CGS_RULE_WORK_MEMORY_BYTES", str(512 * 1024 * 1024)))
WIKI_RULE_WORK_PROCESS_SECONDS = float(os.environ.get("CGS_RULE_WORK_PROCESS_SECONDS", "45"))
WIKI_RULE_WORK_LEASE_SECONDS = float(os.environ.get("CGS_RULE_WORK_LEASE_SECONDS", "60"))
WIKI_RULE_WORK_CONCURRENCY = int(os.environ.get("CGS_RULE_WORK_CONCURRENCY", "2"))

# Enabling authoring also requires live database-role exclusion; a flag alone
# cannot fence a server running an older image.
WIKI_SYMBOLIC_HISTORY_WRITES = os.environ.get("CGS_SYMBOLIC_HISTORY_WRITES", "0") == "1"
WIKI_SCOPED_AUTHORITY_WRITES = os.environ.get("CGS_SCOPED_AUTHORITY_WRITES", "0") == "1"
WIKI_AUTHORITY_ENACTMENT_WRITES = os.environ.get("CGS_AUTHORITY_ENACTMENT_WRITES", "0") == "1"
WIKI_AUTHORITY_KNOWLEDGE_WRITES = os.environ.get("CGS_AUTHORITY_KNOWLEDGE_WRITES", "0") == "1"
WIKI_PROPERTY_POLICY_WRITES = (os.environ.get("CGS_PROPERTY_POLICY_WRITES", "0") == "1"
    and WIKI_SCOPED_AUTHORITY_WRITES and os.environ.get("CGS_AUTHORITY_RUNTIME_EPOCH") in ("author-knowledge-v17", "author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24"))
WIKI_WORLD_LAW_WRITES = (os.environ.get("CGS_WORLD_LAW_WRITES", "0") == "1"
    and WIKI_SCOPED_AUTHORITY_WRITES and os.environ.get("CGS_AUTHORITY_RUNTIME_EPOCH") in ("author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24"))
WIKI_CONTINUITY_WRITES = (os.environ.get("CGS_CONTINUITY_WRITES", "0") == "1"
    and WIKI_WORLD_LAW_WRITES and os.environ.get("CGS_AUTHORITY_RUNTIME_EPOCH") in ("author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24"))
WIKI_AUTHORITY_RUNTIME_EPOCH = os.environ.get("CGS_AUTHORITY_RUNTIME_EPOCH", "")
WIKI_RESPONSE_MODEL_WRITES = (WIKI_PROPERTY_POLICY_WRITES and WIKI_AUTHORITY_RUNTIME_EPOCH in ("author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24")
    and os.environ.get("CGS_RESPONSE_MODEL_WRITES", "0") == "1")
WIKI_MODIFIER_SUPPORT_WRITES = (WIKI_PROPERTY_POLICY_WRITES and WIKI_AUTHORITY_RUNTIME_EPOCH in ("author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24")
    and os.environ.get("CGS_MODIFIER_SUPPORT_WRITES", "0") == "1")
WIKI_POSITION_WRITES = (WIKI_MODIFIER_SUPPORT_WRITES and WIKI_AUTHORITY_RUNTIME_EPOCH in ("author-knowledge-v23", "author-knowledge-v24")
    and os.environ.get("CGS_POSITION_WRITES", "0") == "1")
WIKI_COMPATIBLE_RUNTIME_ROLE = os.environ.get("CGS_COMPATIBLE_RUNTIME_ROLE", "")
WIKI_SIGNAL_WRITES = (WIKI_POSITION_WRITES and WIKI_AUTHORITY_RUNTIME_EPOCH == "author-knowledge-v24"
    and os.environ.get("CGS_SIGNAL_WRITES", "0") == "1")
WIKI_RETIRED_RUNTIME_ROLES = tuple(filter(None, os.environ.get("CGS_RETIRED_RUNTIME_ROLES", "").split(",")))
