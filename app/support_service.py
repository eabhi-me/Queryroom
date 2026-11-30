import hashlib
import smtplib
import sqlite3
import ssl
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, SecretStr, UUID4
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.desktop_support import FEEDBACK_RECIPIENT, Feedback


class SupportSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="QUERYROOM_SUPPORT_")
    db: Path = Path("queryroom-support.db")
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from: str = ""


class Install(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID4


def deliver_feedback(settings: SupportSettings, message: str) -> None:
    email = EmailMessage()
    email["From"] = settings.smtp_from or settings.smtp_user
    email["To"] = FEEDBACK_RECIPIENT
    email["Subject"] = "Queryroom feedback"
    email.set_content(message)
    with smtplib.SMTP_SSL(
        settings.smtp_host, settings.smtp_port, context=ssl.create_default_context(), timeout=8,
    ) as smtp:
        smtp.login(settings.smtp_user, settings.smtp_password.get_secret_value())
        smtp.send_message(email)


def create_support_service(settings: SupportSettings | None = None, *, mailer=deliver_feedback) -> FastAPI:
    settings = settings or SupportSettings()

    @contextmanager
    def storage():
        with closing(sqlite3.connect(settings.db, timeout=5)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS installs (id_hash TEXT PRIMARY KEY)")
            db.execute("CREATE TABLE IF NOT EXISTS feedback_quota (day TEXT PRIMARY KEY, used INTEGER NOT NULL)")
            yield db

    service = FastAPI(title="Queryroom Support", docs_url=None, redoc_url=None, openapi_url=None)

    @service.post("/v1/installs", status_code=204)
    def record_install(data: Install):
        identifier = hashlib.sha256(data.id.bytes).hexdigest()
        with storage() as db:
            db.execute("INSERT OR IGNORE INTO installs (id_hash) VALUES (?)", (identifier,))

    @service.get("/v1/installs")
    def install_count():
        with storage() as db:
            total = db.execute("SELECT count(*) FROM installs").fetchone()[0]
        return {"opt_in_installations": total}

    @service.post("/v1/feedback", status_code=204)
    def feedback(data: Feedback):
        if not (settings.smtp_host and settings.smtp_user and settings.smtp_password):
            raise HTTPException(503, "Email delivery is not configured.")
        today = datetime.now(UTC).date().isoformat()
        with storage() as db:
            db.execute("DELETE FROM feedback_quota WHERE day < ?", (today,))
            reserved = db.execute(
                "INSERT INTO feedback_quota (day, used) VALUES (?, 1) "
                "ON CONFLICT (day) DO UPDATE SET used = used + 1 WHERE used < 15",
                (today,),
            )
            if not reserved.rowcount:
                raise HTTPException(429, "The feedback limit for today has been reached.")
        try:
            mailer(settings, data.message)
        except (OSError, smtplib.SMTPException) as exc:
            raise HTTPException(502, "The email service did not accept the feedback.") from exc

    return service


app = create_support_service()
