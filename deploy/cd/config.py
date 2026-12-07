#!/usr/bin/env python3
"""Configuration for the generic CD controller (toolkit v2).

Loads, in order (later sources win):
  1. a JSON config file — ``CD_CONFIG_FILE`` env var, else ``config.json``
     next to this file, else none;
  2. environment variables (the names in ``config/app.env.example``);
  3. built-in defaults.

Validation never logs or returns secret values — errors name the field
only. ``load(strict=False)`` is used at import time so the controller can
be imported by tests without a live VPS config; ``main()`` calls
``validate(strict=True)`` before doing anything.

v2.0 scope: Prisma + GHCR only. Docker Hub and non-Prisma migration tools
are not implemented; see ``docs/MIGRATION_ADAPTERS.md`` for the adapter
interface a future adapter must satisfy.
"""

import json
import os
import pathlib
import re

_Hostname = re.compile(r"^[A-Za-z0-9.-]+$")
_Slug = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_Sha256 = re.compile(r"^sha256:[a-f0-9]{64}$")

DEFAULTS = {
    "app_slug": "my-app",
    "app_name": "My App",
    "repo_url": "https://github.com/example/my-app",
    "registry": "ghcr.io",
    "image_repo": "ghcr.io/example/my-app",
    "compose_project": "my-app-source",
    "service": "app",
    "container": "my-app",
    "dependency_containers": ["redis"],
    "repo_dir": "/opt/my-app-source",
    "compose_file": "compose.vps.yml",
    "env_file": "/opt/my-app/.env.production",
    "cd_state_dir": "/opt/my-app/intelligent-cd",
    "records_dir": "/opt/my-app/release-records",
    "backup_service_file": "/opt/my-app/secrets/pg-backup.conf",
    "reviewed_compose_candidate": "/opt/my-app/release-preparation/initial/final.json",
    "health_url": "https://app.example.com/api/health",
    "health_json_keys": ["status", "database"],
    "health_timeout": 180,
    "db_host": "db.example.com",
    "db_port": 5432,
    "db_name": "postgres",
    "db_sslmode": "verify-full",
    "backup_service_name": "app_backup",
    "migration_table": "public._prisma_migrations",
    "migration_dir": "prisma/migrations",
    "migration_tool": "prisma",
    "migrator_command": "migrate deploy",
    "migration_extension": "prisma_postgres",
    "pg_image": "postgres:17-alpine@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73",
    "poll_seconds": 60,
    "backup_time": "03:00",
    "backup_timezone": "Asia/Dhaka",
    "min_free_gb": 10,
    "retention_rollback_tags": 5,
    "retention_backups": 7,
    "retention_days": 30,
    "initial_image_id": "",
    "single_writer_statement": "",
    # JSON-config-only values (lists / objects); env vars cannot express them.
    "allowed_env_changes": [],
    "allowed_runtime_users": ["", "node", "1000", "1000:1000", "node:node"],
    "excluded_paths": ["app/api/"],
    "key_file": None,
    "required_env_keys": [],
    "required_mounts": [],
    "review_path": "deploy/cd/application-review.json",
    "reviewable_paths": ["app/", "components/", "hooks/", "lib/", "domain/", "types/"],
    "safe_asset_prefixes": ["public/", "app/", "components/"],
    "safe_extensions": [".css", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".ico", ".woff", ".woff2"],
    "safe_files": ["README.md", "AGENTS.md"],
    "safe_paths": ["docs/"],
    "schema_paths": ["prisma/", "prisma.config.ts"],
    "writers": [{"name": "app", "service": "app", "container": "my-app", "stop": True}],
}

# env var -> (config key, parser)
_ENV = {
    "APP_SLUG": ("app_slug", str),
    "APP_NAME": ("app_name", str),
    "REPO_URL": ("repo_url", str),
    "REGISTRY": ("registry", str),
    "IMAGE_REPO": ("image_repo", str),
    "COMPOSE_PROJECT": ("compose_project", str),
    "SERVICE": ("service", str),
    "CONTAINER": ("container", str),
    "DEPENDENCY_CONTAINERS": ("dependency_containers", "csv"),
    "REPO_DIR": ("repo_dir", str),
    "COMPOSE_FILE": ("compose_file", str),
    "ENV_FILE": ("env_file", str),
    "CD_STATE_DIR": ("cd_state_dir", str),
    "RECORDS_DIR": ("records_dir", str),
    "BACKUP_SERVICE_FILE": ("backup_service_file", str),
    "REVIEWED_COMPOSE_CANDIDATE": ("reviewed_compose_candidate", str),
    "HEALTH_URL": ("health_url", str),
    "HEALTH_JSON_KEYS": ("health_json_keys", "csv"),
    "HEALTH_TIMEOUT": ("health_timeout", int),
    "DB_HOST": ("db_host", str),
    "DB_PORT": ("db_port", int),
    "DB_NAME": ("db_name", str),
    "DB_SSLMODE": ("db_sslmode", str),
    "BACKUP_SERVICE_NAME": ("backup_service_name", str),
    "MIGRATION_TABLE": ("migration_table", str),
    "MIGRATION_DIR": ("migration_dir", str),
    "MIGRATION_TOOL": ("migration_tool", str),
    "MIGRATOR_COMMAND": ("migrator_command", str),
    "MIGRATION_EXTENSION": ("migration_extension", str),
    "PG_IMAGE": ("pg_image", str),
    "POLL_SECONDS": ("poll_seconds", int),
    "BACKUP_TIME": ("backup_time", str),
    "BACKUP_TIMEZONE": ("backup_timezone", str),
    "MIN_FREE_GB": ("min_free_gb", int),
    "RETENTION_ROLLBACK_TAGS": ("retention_rollback_tags", int),
    "RETENTION_BACKUPS": ("retention_backups", int),
    "RETENTION_DAYS": ("retention_days", int),
    "INITIAL_IMAGE_ID": ("initial_image_id", str),
    "SINGLE_WRITER_STATEMENT": ("single_writer_statement", str),
}


def _parse(parser, raw):
    if parser == "csv":
        return [v.strip() for v in raw.split(",") if v.strip()]
    return parser(raw)


class Config:
    """A validated (or default) CD configuration. Attribute access only."""

    def __init__(self, values):
        self._values = dict(values)
        for key, value in values.items():
            setattr(self, key, value)

    def as_dict(self):
        return dict(self._values)

    # Derived values -------------------------------------------------
    @property
    def image_repo_pattern(self):
        """Regex matching ``<image_repo>@sha256:<64 hex>`` exactly."""
        return re.escape(self.image_repo) + r"@sha256:[a-f0-9]{64}"

    @property
    def lock_file(self):
        return pathlib.Path("/run/lock") / f"{self.app_slug}-release-preparation.lock"

    @property
    def state_dir(self):
        return pathlib.Path(self.cd_state_dir)

    @property
    def records(self):
        return pathlib.Path(self.records_dir)

    @property
    def compose_base(self):
        return pathlib.Path(self.repo_dir) / self.compose_file

    @property
    def single_writer_text(self):
        if self.single_writer_statement:
            return self.single_writer_statement
        return self.app_slug.upper().replace("-", "_") + "_IS_ONLY_PRODUCTION_WRITER"


def _from_json_file(path):
    if path is None:
        return {}
    p = pathlib.Path(path)
    if not p.is_file():
        return {}
    data = json.loads(p.read_text())
    if not isinstance(data, dict):
        raise ValueError("config file must be a JSON object")
    data.pop("_comment", None)
    unknown = sorted(set(data) - set(DEFAULTS))
    if unknown:
        raise ValueError("unknown config keys: " + ", ".join(unknown))
    return data


def load_config(overrides=None, env=None, config_file=None):
    """Build a Config from JSON file + env + overrides. No validation here."""
    env = os.environ if env is None else env
    if config_file is None:
        config_file = env.get("CD_CONFIG_FILE")
    if config_file is None:
        sibling = pathlib.Path(__file__).resolve().parent / "config.json"
        config_file = str(sibling) if sibling.is_file() else None
    values = dict(DEFAULTS)
    values.update(_from_json_file(config_file))
    for var, (key, parser) in _ENV.items():
        if var in env and env[var] != "":
            values[key] = _parse(parser, env[var])
    if overrides:
        unknown = sorted(set(overrides) - set(DEFAULTS))
        if unknown:
            raise ValueError("unknown config keys: " + ", ".join(unknown))
        values.update(overrides)
    return Config(values)


def validate(cfg, strict=True):
    """Raise ValueError (field name only) on a bad config.

    In non-strict mode only structural checks run, so tests can import the
    controller with placeholder defaults. Strict mode is required before
    any VPS action and additionally requires the reviewed baseline.
    """
    if not _Slug.fullmatch(cfg.app_slug or ""):
        raise ValueError("app_slug")
    if not cfg.repo_url.startswith("https://github.com/"):
        raise ValueError("repo_url")
    if not cfg.registry or "/" in cfg.registry:
        raise ValueError("registry")
    if cfg.registry != "ghcr.io":
        raise ValueError("registry: v2.0 supports ghcr.io only")
    if not cfg.image_repo.startswith(cfg.registry + "/"):
        raise ValueError("image_repo")
    if not cfg.health_url.startswith("https://"):
        raise ValueError("health_url")
    if not cfg.health_json_keys:
        raise ValueError("health_json_keys")
    if not _Hostname.fullmatch(cfg.db_host or ""):
        raise ValueError("db_host")
    if not (1 <= int(cfg.db_port) <= 65535):
        raise ValueError("db_port")
    if cfg.db_sslmode != "verify-full":
        raise ValueError("db_sslmode")
    if cfg.migration_tool != "prisma":
        raise ValueError("migration_tool: v2.0 supports prisma only")
    if not cfg.migrator_command.strip():
        raise ValueError("migrator_command")
    if not cfg.writers:
        raise ValueError("writers")
    for writer in cfg.writers:
        if not isinstance(writer, dict) or not writer.get("service") or not writer.get("container"):
            raise ValueError("writers")
    if strict:
        if not _Sha256.fullmatch(cfg.initial_image_id or ""):
            raise ValueError("initial_image_id")
        if not cfg.reviewed_compose_candidate:
            raise ValueError("reviewed_compose_candidate")
    return cfg


def load(strict=False, **kwargs):
    """Load config from the usual sources and validate it."""
    return validate(load_config(**kwargs), strict=strict)
