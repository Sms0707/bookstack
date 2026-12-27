from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Local development sets DATABASE_URL. On AWS the parts are injected separately.
    database_url: str | None = None
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "bookstack"
    db_user: str = "bookstack"
    db_password: str = "bookstack"
    db_sslmode: str = "prefer"

    jwt_secret: str  # no default on purpose: refuse to start without one
    jwt_expiry_minutes: int = 60
    allowed_email_domain: str = "vitstudent.ac.in"

    max_active_loans: int = 3
    pickup_window_hours: int = 24
    loan_days: int = 14
    max_renewals: int = 1
    fine_per_day: int = 5  # whole rupees
    fine_block_threshold: int = 100
    due_reminder_days: int = 2

    notifications_bucket: str | None = None  # S3; unset = write to local_outbox_dir
    local_outbox_dir: str = ".outbox"

    @property
    def sqlalchemy_url(self) -> str | URL:
        if self.database_url:
            return self.database_url
        return URL.create(
            "postgresql+psycopg",
            username=self.db_user,
            password=self.db_password,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
            query={"sslmode": self.db_sslmode},
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
