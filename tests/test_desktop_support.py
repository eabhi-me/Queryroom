import json
import sqlite3
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient, MockTransport, Response

from app.desktop_support import FEEDBACK_RECIPIENT, register_desktop_support
from app.security import admin_user, current_user
from app.support_service import SupportSettings, create_support_service, deliver_feedback
from scripts.desktop import settings_file, workspace_settings


async def test_desktop_sends_one_identifier_only_after_consent(tmp_path, monkeypatch):
    requests = []
    monkeypatch.setenv("QUERYROOM_SUPPORT_URL", "http://127.0.0.1:8081")

    def record(request):
        requests.append((request.url.path, json.loads(request.content)))
        return Response(204)

    monkeypatch.setattr(
        "app.desktop_support.httpx.AsyncClient", lambda **kwargs: AsyncClient(transport=MockTransport(record)),
    )
    service = FastAPI()
    service.dependency_overrides[admin_user] = lambda: object()
    service.dependency_overrides[current_user] = lambda: object()
    register_desktop_support(service, tmp_path, tmp_path)
    async with AsyncClient(transport=ASGITransport(app=service), base_url="http://test") as client:
        base = "/api/desktop/support"
        assert (await client.get(base)).json() == {"configured": True, "enabled": False, "recorded": False}
        assert requests == []
        for consent in (True, True, False, True):
            result = await client.put(base + "/install-sharing", json={"enabled": consent})
            assert result.status_code == 200
            assert result.json()["enabled"] == consent
        assert len(requests) == 1 and requests[0][0] == "/v1/installs"
        assert set(requests[0][1]) == {"id"}
        assert (await client.post(base + "/feedback", json={"message": "A test note."})).status_code == 204
        assert requests[1] == ("/v1/feedback", {"message": "A test note."})


def test_support_service_stores_only_a_deduplicated_install_hash(tmp_path):
    path = tmp_path / "support.db"
    install_id = str(uuid4())
    with TestClient(create_support_service(SupportSettings(db=path))) as client:
        for _ in range(2):
            assert client.post("/v1/installs", json={"id": install_id}).status_code == 204
        assert client.post("/v1/installs", json={"id": str(uuid4()), "device": "private"}).status_code == 422
        assert client.get("/v1/installs").json() == {"opt_in_installations": 1}
        assert client.post("/v1/feedback", json={"message": "Sample feedback"}).status_code == 503
    with sqlite3.connect(path) as database:
        (stored,) = database.execute("SELECT id_hash FROM installs").fetchone()
    assert stored != install_id and len(stored) == 64


def test_feedback_uses_fixed_recipient_and_daily_limit(tmp_path, monkeypatch):
    messages = []

    class MailServer:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def login(self, user, password):
            assert user == "sender@example.com" and password == "test-secret"

        def send_message(self, email):
            messages.append((email["To"], email["Subject"], email.get_content().strip()))

    monkeypatch.setattr("app.support_service.smtplib.SMTP_SSL", MailServer)
    settings = SupportSettings(
        db=tmp_path / "support.db", smtp_host="smtp.example.com", smtp_user="sender@example.com",
        smtp_password="test-secret",
    )
    with TestClient(create_support_service(settings, mailer=deliver_feedback)) as client:
        assert client.post("/v1/feedback", json={"message": "Sample feedback", "to": "other@example.com"}).status_code == 422
        for _ in range(15):
            assert client.post("/v1/feedback", json={"message": "Sample feedback"}).status_code == 204
        assert client.post("/v1/feedback", json={"message": "Sample feedback"}).status_code == 429
    assert messages == [(FEEDBACK_RECIPIENT, "Queryroom feedback", "Sample feedback")] * 15


def test_desktop_uses_postgresql_only_when_explicitly_selected(tmp_path, monkeypatch):
    file = tmp_path / ".env"
    settings_file(file)
    original = file.read_text(encoding="utf-8")
    url = "postgresql+psycopg://owner:example@127.0.0.1:5432/queryroom"
    legacy = original.replace("QUERYROOM_WORKSPACE=sqlite\n", "").replace("DATABASE_URL=\n", f"DATABASE_URL={url}\n")
    file.write_text(legacy, encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://other:example@another.example/queryroom")
    monkeypatch.setenv("REDIS_URL", "redis://another.example/0")
    calls = []
    monkeypatch.setattr("scripts.desktop.migrate", lambda _migrations, config: calls.append(config.database_url))

    local = workspace_settings(file, tmp_path)
    assert local.desktop_storage == "local" and local.redis_url is None
    assert calls == [local.database_url] and local.database_url.startswith("sqlite+aiosqlite:///")
    assert file.read_text(encoding="utf-8") == legacy

    file.write_text(legacy + "QUERYROOM_WORKSPACE=postgresql\n", encoding="utf-8")
    postgres = workspace_settings(file, tmp_path)
    assert postgres.desktop_storage is None
    assert calls[-1] == url + "?connect_timeout=5"
    forced = workspace_settings(file, tmp_path, force_local=True)
    assert forced.database_url == local.database_url
