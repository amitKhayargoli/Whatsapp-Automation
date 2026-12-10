"""Photo storage for service images.

Two modes, chosen by environment:
- Cloudinary (production): if CLOUDINARY_CLOUD_NAME + CLOUDINARY_API_KEY +
  CLOUDINARY_API_SECRET are set, photos upload to Cloudinary via its signed
  upload API and the returned secure_url (a public CDN link, which WhatsApp
  requires) is stored as the service's photo_url.
- Local (demo/dev): otherwise files are saved under app/uploads/{slug}/ and
  served at /uploads/... . WhatsApp/Meta cannot fetch localhost or relative
  URLs, so local mode only works for the dashboard/demo unless the app is
  deployed publicly and PUBLIC_BASE_URL is set to its public origin.

Credentials are read from the environment only — never hardcode them.
"""
import hashlib
import logging
import time
import uuid
from pathlib import Path

import httpx

import config

logger = logging.getLogger(__name__)

MAX_PHOTO_BYTES = 5 * 1024 * 1024  # 5 MB

# Detected type -> file extension. Validation checks magic bytes, not just
# the filename/content-type a browser claims.
_IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

# Test hook: tests inject httpx.MockTransport here; None = real network.
_transport = None


def cloudinary_configured() -> bool:
    return bool(config.CLOUDINARY_CLOUD_NAME and config.CLOUDINARY_API_KEY
                and config.CLOUDINARY_API_SECRET)


def storage_mode() -> str:
    return "cloudinary" if cloudinary_configured() else "local"


def _detect_image_type(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_image(filename: str, content_type: str, data: bytes) -> str:
    """Validate an uploaded photo; returns its extension (e.g. '.jpg').

    Raises ValueError with a user-facing message when rejected.
    """
    if not data:
        raise ValueError("No photo was selected.")
    if len(data) > MAX_PHOTO_BYTES:
        raise ValueError(
            f"Photo is too large ({len(data) / 1024 / 1024:.1f} MB). "
            "Maximum size is 5 MB.")
    detected = _detect_image_type(data)
    if detected is None:
        raise ValueError(
            "That file is not a supported image. "
            "Please upload a JPG, PNG or WebP photo.")
    return _IMAGE_TYPES[detected]


def upload_photo(business_slug: str, filename: str, content_type: str,
                 data: bytes) -> str:
    """Store a service photo and return the URL to save as photo_url.

    Raises ValueError for invalid images, RuntimeError if the upload fails.
    """
    ext = validate_image(filename, content_type, data)
    if cloudinary_configured():
        return _upload_cloudinary(business_slug, filename, content_type, data)
    return _save_local(business_slug, ext, data)


def _upload_cloudinary(business_slug: str, filename: str, content_type: str,
                       data: bytes) -> str:
    folder = f"whatsapp-spa-salon/{business_slug}"
    timestamp = str(int(time.time()))
    # Cloudinary signature: SHA1 of alphabetically sorted signed params
    # (folder, timestamp) followed by the API secret.
    to_sign = f"folder={folder}&timestamp={timestamp}"
    signature = hashlib.sha1(
        (to_sign + config.CLOUDINARY_API_SECRET).encode()).hexdigest()
    url = (f"https://api.cloudinary.com/v1_1/"
           f"{config.CLOUDINARY_CLOUD_NAME}/image/upload")
    try:
        with httpx.Client(timeout=30, transport=_transport) as client:
            resp = client.post(
                url,
                data={"api_key": config.CLOUDINARY_API_KEY,
                      "timestamp": timestamp,
                      "folder": folder,
                      "signature": signature},
                files={"file": (filename or "photo", data, content_type)})
        resp.raise_for_status()
        secure_url = resp.json()["secure_url"]
    except Exception as exc:  # network, HTTP, or malformed response
        logger.exception("Cloudinary upload failed")
        raise RuntimeError(
            "Photo upload to Cloudinary failed. Check the Cloudinary "
            "settings in .env and try again.") from exc
    # Cap width + auto quality/format so WhatsApp cards load fast.
    return secure_url.replace(
        "/upload/", "/upload/w_1200,c_limit,q_auto,f_auto/", 1)


def _save_local(business_slug: str, ext: str, data: bytes) -> str:
    uploads_dir = Path(config.UPLOADS_DIR)
    dest_dir = uploads_dir / business_slug
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{ext}"
    (dest_dir / name).write_bytes(data)
    path = f"/uploads/{business_slug}/{name}"
    logger.warning(
        "Photo saved locally at %s (demo/dev mode). WhatsApp needs a "
        "public image URL: set Cloudinary env vars, or deploy publicly "
        "and set PUBLIC_BASE_URL.", path)
    if config.PUBLIC_BASE_URL:
        return config.PUBLIC_BASE_URL.rstrip("/") + path
    return path
