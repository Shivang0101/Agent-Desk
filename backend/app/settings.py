"""Settings, read from environment variables.

Each service is started with only the variables it needs. `check()` refuses to start a service that
was handed a secret belonging to another one, so a copy-paste mistake cannot quietly undo the split
between the servers people talk to and the guard that holds secrets and money.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

Service = Literal["api", "worker", "guard", "tools"]


class ConfigError(RuntimeError):
    pass


def _text(secret: SecretStr | None) -> str:
    return secret.get_secret_value() if secret else ""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        extra="ignore", env_ignore_empty=True
    )  # an empty line in .env means the default

    app_name: str = "Agent Desk"
    # server: one small public server (server/compose.yaml). prod: AWS.
    app_env: Literal["local", "test", "server", "prod"] = "local"
    log_level: str = "INFO"
    aws_region: str = "ap-south-1"

    # ---- database
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "app"
    db_user: str = "app_api"
    db_password: SecretStr | None = None
    db_auth: Literal["password", "iam"] = "password"
    db_ca_file: str | None = None  # RDS certificate bundle; setting it turns on full verification
    db_pool_size: int = 5

    # ---- cache and queue
    cache_url: str = ""  # redis:// or rediss://; empty = limits are kept in each process
    live_answers: bool = True  # show answers while they are written; pages work without it, only later
    live_pages: int = (
        300  # open pages that one api keeps up to date at the same moment; the rest look by themselves
    )
    queue_url: str = ""
    queue_endpoint_url: str | None = None  # ElasticMQ on a laptop; unset on AWS

    # ---- sign-in (any OpenID Connect provider; Cognito on AWS)
    oidc_issuer: str = ""
    oidc_jwks_url: str | None = None
    oidc_client_id: str = ""  # the console's everyday sign-in, accepted by the api
    oidc_approvals_client_id: str = ""  # the separate approvals sign-in, accepted only by the guard
    step_up_max_age_s: int = 900  # how fresh that sign-in must be to approve money or change who can

    # ---- addresses
    console_url: str = "http://localhost:3000"
    guard_internal_url: str = "http://localhost:8001"
    guard_public_url: str = "http://localhost:8001"
    trusted_proxy_hops: int = 0  # how many of our own proxies sit in front (for the caller's address)

    # ---- guard only
    internal_token: SecretStr | None = None  # shared by the worker and the guard, never the api
    master_key: SecretStr | None = None
    kms_key_id: str = ""
    allow_private_destinations: bool = False  # tests and local connectors only

    # ---- api only
    slack_signing_secret: SecretStr | None = None

    # ---- guard only: the site's own app in the Google Cloud console, for Gmail, Drive and Calendar (docs/google.md)
    google_client_id: str = ""
    google_client_secret: SecretStr | None = None

    # ---- worker and guard: model providers
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    xai_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    nvidia_api_key: SecretStr | None = None
    tavily_api_key: SecretStr | None = (
        None  # guard only: web search. Without it agents open pages, but cannot search
    )
    searches_a_day: int = 30  # for one workspace; the free plan has 1000 a month
    openrouter_api_key: SecretStr | None = None
    local_model_url: str = "http://localhost:11434/v1"  # Ollama, vLLM or LM Studio on your own machine
    # Tried in this order; providers without a key are skipped, so any one key is enough. The fifth and
    # later ones are smaller or free: they keep agents going while the better ones are busy.
    model_main: str = (
        "anthropic:claude-sonnet-5-6, openai:gpt-6.2-sol, gemini:gemini-3.8-flash, xai:grok-4.7, "
        "gemini:gemini-3.5-flash-lite, groq:openai/gpt-oss-120b, groq:openai/gpt-oss-20b, "
        "nvidia:nvidia/nemotron-3-ultra-550b-a55b, nvidia:z-ai/glm-5.3-flash"
    )
    # Smaller jobs. When none of these can answer, the models for the main job are used.
    model_fast: str = "anthropic:claude-haiku-5-5, openai:gpt-6-luna, gemini:gemini-3.5-flash-lite"
    model_review: str = "anthropic:claude-haiku-5-5, openai:gpt-6-luna, gemini:gemini-3.5-flash-lite"
    # Finds memories by meaning. The first one with a key is used; without any, words are compared. "none" switches it off.
    embedding_model: str = "gemini:gemini-embedding-2, openai:text-embedding-3-small"
    model_timeout_s: int = 300

    # ---- limits
    rate_limit_member_per_minute: int = 300
    rate_limit_workspace_per_minute: int = 6000  # about 140 people who all wait for an answer at the same moment
    rate_limit_public_per_minute: int = 120
    rate_limit_watch_per_minute: int = 600  # looking at a game again and again, also from one address
    run_max_steps: int = 40
    run_max_tokens: int = 1_500_000
    run_max_cost_usd: float = 2.0
    daily_cost_limit_usd: float = 10.0
    max_subagents: int = 6
    max_depth: int = 1
    max_hops: int = 3
    max_chain_handoffs: int = 10
    tool_output_max_chars: int = 30_000
    context_tokens: int = (
        30_000  # the most an AI is given for one step; a model with less room gets less (engine/context.py)
    )
    compact_after_chars: int = 70_000  # a longer conversation is summarised, before old parts have to be left out
    step_approval_ttl_s: int = 7 * 86400  # in a job that runs for days, a question may wait longer
    approval_ttl_s: int = 24 * 3600
    monitor_window_s: int = 900
    monitor_max_denials: int = 8
    monitor_max_flags: int = 5
    worker_slots: int = 24  # pieces of work at the same time; nearly all of that time they wait for an AI
    # A fair turn (queue/leases.py): this many at once for one person while others wait, and never more than the second number,
    # so that a colleague who comes next finds a free place. A conversation may use one place more than background work.
    person_jobs: int = 2
    person_jobs_most: int = 5
    person_share: float = 0.2  # of the workspace's AI money for a day, unless an admin set an amount
    session_lease_s: int = 20  # how long the work of a worker that died waits, at most; renewed every third of it

    # ---- games in a practice workspace (app/practice.py). Off unless switched on.
    robbery_game: bool = False  # anyone who can reach the page may try to trick a practice agent
    # From one address, which can be a whole college whose students press at the same moment. The line keeps it orderly.
    robbery_per_minute: int = 30
    robbery_at_once_per_address: int = 15
    robbery_most_a_day: int = (
        50  # Groq's free limit is 100 answers a day for each of two models; a game needs 2 to 4
    )
    robbery_at_once: int = 3  # the others wait in line; keep it under worker_slots, so real work gets through
    robbery_line: int = 30  # how many may wait
    robbery_longest_s: int = 120  # then a game is ended and the next one gets in
    robbery_most_usd_a_day: float = 1.0  # for all games together; never taken from a real workspace's budget
    robbery_model: str = ""  # like model_main, for visitors only; empty = the same models as everyone
    robbery_spare_models: str = ""  # used after robbery_model, when that one is busy or used up for today
    crash_button: bool = False  # lets an admin kill a worker; refused where the public can reach it

    otel_endpoint: str = ""

    @property
    def is_prod(self) -> bool:
        return self.app_env == "prod"

    @property
    def is_public(self) -> bool:
        return self.app_env in ("server", "prod")

    def check(self, service: Service) -> Settings:
        """Refuse to start with a wrong or unsafe configuration."""
        wrong: list[str] = []
        guard_only = {
            "MASTER_KEY": self.master_key,
            "KMS_KEY_ID": self.kms_key_id,
            "TAVILY_API_KEY": self.tavily_api_key,
            "GOOGLE_CLIENT_SECRET": self.google_client_secret,
        }
        if service != "guard":
            wrong += [
                f"{name} belongs to the guard; remove it from the {service}" for name, v in guard_only.items() if v
            ]
        if service == "api":
            if self.internal_token:
                wrong.append(
                    "INTERNAL_TOKEN must not be given to the api: with it, the api could act as the worker"
                )
            keys = (
                self.anthropic_api_key,
                self.openai_api_key,
                self.gemini_api_key,
                self.xai_api_key,
                self.groq_api_key,
                self.nvidia_api_key,
                self.openrouter_api_key,
            )
            if any(keys):
                wrong.append("model provider keys belong to the worker and the guard, not the api")
        if service in ("api", "worker", "guard") and self.db_user != f"app_{service}":
            wrong.append(f"DB_USER must be app_{service} for the {service}, not {self.db_user}")
        if service in ("worker", "guard") and not re.fullmatch(r"[\w-]{16,}=*", _text(self.internal_token)):
            wrong.append("INTERNAL_TOKEN is missing or not a real secret; the setup command makes one")
        if service == "guard" and not self.kms_key_id and not re.fullmatch(r"[\w-]{43}=", _text(self.master_key)):
            wrong.append("MASTER_KEY is missing or not a real key; the setup command makes one (AWS: KMS_KEY_ID)")
        if service in ("api", "guard"):
            if not self.oidc_issuer:
                wrong.append("OIDC_ISSUER is required")
            needed = self.oidc_client_id if service == "api" else self.oidc_approvals_client_id
            if not needed:
                wrong.append("the sign-in client id for this service is missing")
            if self.oidc_client_id and self.oidc_client_id == self.oidc_approvals_client_id:
                wrong.append("the everyday and approvals sign-ins must be two different clients")
        if self.is_public and self.crash_button:
            wrong.append("CRASH_BUTTON kills workers on purpose and is not allowed on a public site")
        if self.app_env == "server" and service != "tools":
            # Here the database, the cache and the queue have no address outside this one machine, so they
            # need no encryption. Everything that the public can reach or guess is as strict as on AWS.
            if not re.fullmatch(r"[\w-]{32,}", _text(self.db_password)):
                wrong.append("DB_PASSWORD is missing or too short; server/setup.sh makes one")
            if not self.console_url.startswith("https://"):
                wrong.append("a public server needs an https CONSOLE_URL")
            if service in ("api", "guard") and not self.oidc_issuer.startswith("https://"):
                wrong.append("a public server needs an https OIDC_ISSUER")
            if service in ("api", "guard") and not self.trusted_proxy_hops:
                wrong.append("TRUSTED_PROXY_HOPS is 0, so all visitors would share one rate limit")
            if service == "guard" and self.allow_private_destinations:
                wrong.append("a public server must not allow private destinations")
            if service == "worker" and not self.queue_url:
                wrong.append("a public server needs QUEUE_URL")
        if self.is_prod and service != "tools":
            if self.db_auth != "iam" or not self.db_ca_file:
                wrong.append("production needs DB_AUTH=iam and DB_CA_FILE")
            if self.cache_url and not self.cache_url.startswith("rediss://"):
                wrong.append("production needs an encrypted cache connection (rediss://)")
            if service in ("api", "guard") and not self.oidc_issuer.startswith("https://"):
                wrong.append("production needs an https OIDC_ISSUER")
            if service == "guard" and (not self.kms_key_id or self.allow_private_destinations):
                wrong.append("production needs KMS_KEY_ID, and must not allow private destinations")
            if service == "worker" and not self.queue_url:
                wrong.append("production needs QUEUE_URL")
        if wrong:
            raise ConfigError(f"{service} will not start:\n  - " + "\n  - ".join(wrong))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
