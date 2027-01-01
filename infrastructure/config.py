from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- eventsourcing persistence ---
    # dev default: in-memory sqlite. prod: set PERSISTENCE_MODULE=eventsourcing.postgres
    persistence_module: str = "eventsourcing.sqlite"
    sqlite_dbname: str = ":memory:"
    postgres_dbname: str = ""
    postgres_host: str = "localhost"
    postgres_port: str = "5432"
    postgres_user: str = ""
    postgres_password: str = ""

    # --- Auth0 ---
    auth0_domain: str = ""
    auth0_audience: str = ""
    auth0_claims_namespace: str = "https://drexapi/"
    auth0_client_id: str = ""
    auth0_mgmt_client_id: str = ""
    auth0_mgmt_client_secret: str = ""
    # Accept audience-less (JWE) tokens by asking /userinfo. Off: such tokens are not
    # bound to this API, so any app on the tenant could call it with them.
    auth0_allow_userinfo_tokens: bool = False

    # --- API docs (Scalar at /): where Auth0 sends the browser back after "Authorize".
    # Set it to the docs page's URL in each deployment, and list it among the Auth0 app's
    # Allowed Callback URLs.
    docs_redirect_uri: str = "http://fedora:8000"
    # Locally: a deployed drexapi's base URL (e.g. https://api.example.com). The docs page
    # then lets "Try it" requests go to either this server or that one. Leave it empty in
    # deployments.
    docs_deployed_url: str = ""

    # --- CORS: comma-separated browser origins allowed to call the API, or * ---
    cors_origins: str = "*"

    # --- carousel ingest (shared-secret machine channel) ---
    carousel_ingest_token: str = ""

    # --- trackistor ingest (local PartsPulse scraper; shared-secret machine channel) ---
    trackistor_ingest_token: str = ""

    # --- MCP (projects + forms at /mcp) ---
    # public URL of the MCP endpoint, advertised in OAuth protected-resource metadata
    mcp_resource_url: str = ""

    # --- carousel render/storage/publish adapters ---
    # real render = WeasyPrint+pypdfium (needs system libs); off by default so dev
    # uses the placeholder LocalRenderer.
    carousel_real_render: bool = False
    imagekit_private: str = ""
    imagekit_public: str = ""
    imagekit_url_endpoint: str = ""
    media_root: str = "media"
    media_url: str = "/media/"
    # Meta Graph API (Instagram publish)
    meta_ig_user_id: str = ""
    meta_access_token: str = ""
    meta_graph_version: str = "v23.0"

    # --- bookd narration audio (Cloudflare R2, private bucket; the API presigns GETs) ---
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = ""

    # --- Celery (async carousel render at scale) ---
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/0"

    # --- Mongo read models ---
    # accepts either MONGO_URI or MONGODB_URI
    mongo_uri: str = Field(
        default="", validation_alias=AliasChoices("MONGO_URI", "MONGODB_URI")
    )
    mongo_db: str = "drexapi_projects"

    # --- Razorpay (bookd plans). The secret never leaves drexapi; the key id goes to the app. ---
    razorpay_id: str = Field(
        default="", validation_alias=AliasChoices("RAZORPAY_KEY_ID", "RAZORPAY_ID")
    )
    razorpay_secret: str = Field(
        default="",
        validation_alias=AliasChoices("RAZORPAY_KEY_SECRET", "RAZORPAY_SECRET"),
    )
    # Signs Razorpay's webhooks (Dashboard, Webhooks): subscription renewals, failures and
    # cancellations arrive only that way. Unset, POST /bookd/razorpay/webhook refuses everything.
    razorpay_webhook_secret: str = Field(
        default="", validation_alias=AliasChoices("RAZORPAY_WEBHOOK_SECRET")
    )

    # --- bookd ---
    # Browser origins allowed to call /bookd (comma-separated; * for any; `private` for localhost
    # and local-network addresses on any port, for testing). Requests without an Origin header (the
    # phone apps, servers) aren't affected: this keeps other websites out, not other programs.
    bookd_origins: str = (
        "https://bookd.drexfall.com,http://localhost:8081,http://127.0.0.1:8081"
    )
    # Request header that carries the reader's country (ISO 3166 alpha-2). Cloudflare's proxy
    # sets CF-IPCountry; without it every reader's country is unknown.
    bookd_country_header: str = "CF-IPCountry"
    # Whether a reader whose country is unknown may open books with a country rule.
    bookd_unknown_country_allowed: bool = True
    # Bearer token for bookd's scheduled jobs (POST /bookd/landing/generate). Unset, they refuse everyone.
    bookd_jobs_token: str = ""
    # Salt for the pseudonymous reader ids in usage events. Set it in production; changing it
    # makes earlier events count as other readers.
    bookd_events_salt: str = "bookd-dev-salt"
    # Usage events are deleted after this many days.
    bookd_events_days: int = 400

    def bookd_origin_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.bookd_origins.split(",") if o.strip()]

    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def es_env(self) -> dict[str, str]:
        """Translate settings into the env dict eventsourcing.Application expects."""
        from infrastructure.eventstore import register_legacy_topics

        register_legacy_topics()
        env: dict[str, str] = {"PERSISTENCE_MODULE": self.persistence_module}
        if self.persistence_module.endswith("sqlite"):
            env.update({"SQLITE_DBNAME": self.sqlite_dbname})
        elif self.persistence_module.endswith("postgres"):
            env.update(
                {
                    "POSTGRES_DBNAME": self.postgres_dbname,
                    "POSTGRES_HOST": self.postgres_host,
                    "POSTGRES_PORT": self.postgres_port,
                    "POSTGRES_USER": self.postgres_user,
                    "POSTGRES_PASSWORD": self.postgres_password,
                }
            )
        return env


@lru_cache
def get_settings() -> Settings:
    return Settings()
