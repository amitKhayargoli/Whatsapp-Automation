"""Environment config. Reads a local .env file if present (no extra dependency)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

DATABASE_PATH = os.environ.get("DATABASE_PATH", str(BASE_DIR / "app.db"))
TIMEZONE = os.environ.get("TIMEZONE", "Asia/Kathmandu")

# WhatsApp Cloud API — leave unset for local mock mode (messages go to the outbox table).
WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "")
PHONE_NUMBER_ID = os.environ.get("PHONE_NUMBER_ID", "")
WEBHOOK_VERIFY_TOKEN = os.environ.get("WEBHOOK_VERIFY_TOKEN", "change-me-verify-token")
GRAPH_API_VERSION = os.environ.get("GRAPH_API_VERSION", "v21.0")

# Dashboard
DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "admin")
SESSION_SECRET = os.environ.get("SESSION_SECRET", "dev-secret-change-me")

# Photo storage — set all three Cloudinary values for cloud uploads
# (recommended for production). Leave blank for local demo/dev storage
# under UPLOADS_DIR, served at /uploads/... .
CLOUDINARY_CLOUD_NAME = os.environ.get("CLOUDINARY_CLOUD_NAME", "")
CLOUDINARY_API_KEY = os.environ.get("CLOUDINARY_API_KEY", "")
CLOUDINARY_API_SECRET = os.environ.get("CLOUDINARY_API_SECRET", "")
UPLOADS_DIR = os.environ.get("UPLOADS_DIR", str(BASE_DIR / "uploads"))
# Public origin of this app when deployed (e.g. https://bookings.example.com).
# Only needed for local photo storage so WhatsApp can fetch the image URL.
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "")

# Twilio WhatsApp Sandbox (testing only, while Meta verification is pending).
# Leave SID/token blank for mock mode. Sandbox sender is usually +14155238886.
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
TWILIO_WHATSAPP_FROM = os.environ.get("TWILIO_WHATSAPP_FROM", "+14155238886")
# Set to "1" to verify X-Twilio-Signature on the webhook (recommended once
# live; default off to keep sandbox setup friction-free).
TWILIO_VALIDATE_SIGNATURE = os.environ.get("TWILIO_VALIDATE_SIGNATURE", "") == "1"
# Replies are delivered as TwiML in the webhook response by default:
# Limited trial accounts cannot send free-form WhatsApp via the REST API
# (Twilio error 21654 "ContentSid Required" — templates only). Set to "1"
# only on an upgraded account to send via the REST API instead.
TWILIO_SEND_VIA_API = os.environ.get("TWILIO_SEND_VIA_API", "") == "1"
