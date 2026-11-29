import base64
import os
import secrets
from pathlib import Path


root = Path(__file__).resolve().parents[1]
target = root / ".env"
values = {
    "PLATFORM_DB_PASSWORD": secrets.token_urlsafe(27),
    "CREDENTIAL_KEYS": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    "BOOTSTRAP_PASSWORD": secrets.token_urlsafe(21),
    "DEMO_REVIEWER_PASSWORD": secrets.token_urlsafe(21),
}
template = (root / ".env.example").read_text(encoding="utf-8")
try:
    descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        for line in template.splitlines():
            key = line.partition("=")[0]
            output.write(f"{key}={values[key]}\n" if key in values else f"{line}\n")
except FileExistsError:
    print(".env already exists.")
else:
    print("Created .env. Use BOOTSTRAP_PASSWORD and DEMO_REVIEWER_PASSWORD for local sign-in.")
