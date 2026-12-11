"""FastAPI app: WhatsApp webhook + owner dashboard.

Run:  uvicorn main:app --reload --port 8000
"""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

import config
import dashboard
import db
import flow
import storage
import twilio_adapter
from seed import seed_demo_data


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    seed_demo_data()
    yield


app = FastAPI(title="WhatsApp Automation — Spas & Salons (Phase 1)",
              lifespan=lifespan)
app.include_router(dashboard.router)

# Locally uploaded service photos (demo/dev storage mode; see storage.py).
Path(config.UPLOADS_DIR).mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=config.UPLOADS_DIR),
          name="uploads")


@app.get("/health")
def health():
    return {"status": "ok",
            "whatsapp_mode": "live" if (config.WHATSAPP_TOKEN
                                        and config.PHONE_NUMBER_ID) else "mock",
            "photo_storage": storage.storage_mode(),
            "twilio_mode": twilio_adapter.twilio_mode()}


@app.get("/webhook")
def verify_webhook(
    hub_mode: str = Query("", alias="hub.mode"),
    hub_verify_token: str = Query("", alias="hub.verify_token"),
    hub_challenge: str = Query("", alias="hub.challenge"),
):
    """Meta webhook verification handshake."""
    if hub_mode == "subscribe" and hub_verify_token == config.WEBHOOK_VERIFY_TOKEN:
        return PlainTextResponse(hub_challenge)
    return PlainTextResponse("verification failed", status_code=403)


@app.post("/webhook")
async def receive_webhook(request: Request):
    """Receive Meta message payloads (text + interactive button/list replies)."""
    payload = await request.json()
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            phone_number_id = (value.get("metadata") or {}).get("phone_number_id", "")
            # Phase 1 routing: match by phone_number_id, else fall back to the
            # first (demo) business. Phase 2 makes this strict multi-tenant.
            business = (db.get_business_by_phone_number_id(phone_number_id)
                        or db.first_business())
            if business is None:
                continue
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name", "")
                     for c in value.get("contacts", [])}
            for message in value.get("messages", []):
                phone = message.get("from", "")
                if not phone:
                    continue
                name = names.get(phone, "")
                reply_id, text = None, None
                if message.get("type") == "interactive":
                    interactive = message.get("interactive") or {}
                    reply = (interactive.get("button_reply")
                             or interactive.get("list_reply") or {})
                    reply_id = reply.get("id")
                elif message.get("type") == "text":
                    text = (message.get("text") or {}).get("body", "")
                else:
                    text = ""  # unsupported type -> greeting
                flow.handle_message(business, phone, name,
                                    reply_id=reply_id, text=text)
    return {"status": "ok"}


@app.post("/twilio/webhook")
async def receive_twilio_webhook(request: Request):
    """Twilio WhatsApp Sandbox webhook (form-encoded). Testing only —
    see twilio_adapter.py. Replies are returned as TwiML <Message>
    elements in this HTTP response: Limited trial accounts cannot send
    free-form WhatsApp via the REST API (error 21654), but TwiML replies
    work. TWILIO_SEND_VIA_API=1 (upgraded accounts) switches delivery to
    the REST API and this response is then an empty <Response>."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    if config.TWILIO_VALIDATE_SIGNATURE and config.TWILIO_AUTH_TOKEN:
        signature = request.headers.get("x-twilio-signature", "")
        if not twilio_adapter.validate_signature(str(request.url), form,
                                                 signature):
            return PlainTextResponse("invalid signature", status_code=403)
    twiml = twilio_adapter.handle_twilio_message(form)
    return Response(content=twiml, media_type="application/xml")
