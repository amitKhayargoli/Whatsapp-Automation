"""Twilio WhatsApp Sandbox adapter (testing only).

Meta locked the business account pending verification, so this adapter lets
Amit test the exact same flow engine through Twilio's free WhatsApp sandbox.
Differences from Meta Cloud API:
- Inbound: form-encoded webhook (From=whatsapp:+977..., Body=text, plus
  ButtonPayload/ListId if content templates are ever used).
- Interactive buttons/lists need pre-approved content templates, so menus
  are rendered as numbered text ("Reply with a number: 1) ... 2) ...") and
  the pending option ids are remembered per customer; a numeric reply maps
  back to the same flow reply id the Meta buttons would have sent.
- Outbound: TwiML in the webhook HTTP response (one <Message> per flow
  message, <Media> for photos). Limited trial accounts cannot send
  free-form WhatsApp via the REST API (error 21654 "ContentSid Required"
  — pre-approved templates only), but TwiML replies to an inbound message
  work on trial. Set TWILIO_SEND_VIA_API=1 on an upgraded account to send
  via the REST API instead. Mock outbox recording happens either way.

Sandbox limits: only numbers that sent "join <code>" can chat, sessions last
72 hours, and the sender is Twilio's shared sandbox number. Testing only —
never for real clients.
"""
import base64
import hashlib
import hmac
import re
from xml.sax.saxutils import escape as xml_escape

import httpx

import config
import db
import flow

_transport = None  # tests inject httpx.MockTransport here


def twilio_mode() -> str:
    return "live" if (config.TWILIO_ACCOUNT_SID
                      and config.TWILIO_AUTH_TOKEN) else "mock"


def validate_signature(url: str, form: dict, signature: str) -> bool:
    """Twilio request validation: HMAC-SHA1 of URL + sorted form params."""
    if not config.TWILIO_AUTH_TOKEN or not signature:
        return False
    data = url + "".join(k + form[k] for k in sorted(form))
    digest = hmac.new(config.TWILIO_AUTH_TOKEN.encode(), data.encode(),
                      hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode()
    return hmac.compare_digest(expected, signature)


EMPTY_TWIML = ('<?xml version="1.0" encoding="UTF-8"?>'
               '<Response></Response>')

# Twilio caps a TwiML response at ~10 verbs; a flow turn emits at most
# ~7 messages (info text + gallery photos + menu), so this never bites
# in practice — it only guards against a pathological config.
MAX_TWIML_MESSAGES = 10

_INVALID_XML = re.compile(
    "[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _xml_text(value) -> str:
    return xml_escape(_INVALID_XML.sub("", str(value or "")))


def build_twiml(messages) -> str:
    """messages: list of {"body": str, "media_url": str|None} collected
    during one webhook turn -> TwiML with one <Message> per item."""
    parts = ['<?xml version="1.0" encoding="UTF-8"?>', "<Response>"]
    for msg in messages[:MAX_TWIML_MESSAGES]:
        body = msg.get("body") or ""
        media_url = msg.get("media_url") or ""
        if not body and not media_url:
            continue
        parts.append("<Message>")
        if body:
            parts.append(f"<Body>{_xml_text(body)}</Body>")
        if media_url:
            parts.append(f"<Media>{_xml_text(media_url)}</Media>")
        parts.append("</Message>")
    parts.append("</Response>")
    return "".join(parts)


class TwilioSender:
    """Same send_* interface as whatsapp.py, rendered for Twilio sandbox.

    Default delivery is TwiML: messages are collected in self.messages
    during the webhook turn and returned in the HTTP response. With
    TWILIO_SEND_VIA_API=1 (upgraded accounts only) they go out via the
    REST API instead and the TwiML response is empty.
    """

    def __init__(self):
        self.menu_sent = False  # did this turn end with a numbered menu?
        self.messages = []  # collected for the TwiML response

    # -- low-level send ------------------------------------------------------
    def _send(self, business_id, to_phone, body, media_url=None, options=None):
        payload = {"channel": "twilio", "type": "media" if media_url else "text",
                   "body": body}
        if media_url:
            payload["media_url"] = media_url
        if options:
            payload["options"] = options
        if not config.TWILIO_SEND_VIA_API:
            self.messages.append({"body": body, "media_url": media_url})
            mode = "twiml" if twilio_mode() == "live" else "mock"
            if mode == "mock":
                print(f"[twilio:mock] -> {to_phone}: {body[:300]}")
            db.record_outbox(business_id, to_phone, payload, mode)
            return mode
        if twilio_mode() == "live":
            sender = config.TWILIO_WHATSAPP_FROM or "+14155238886"
            if not sender.startswith("whatsapp:"):
                sender = f"whatsapp:{sender}"
            data = {"From": sender, "To": f"whatsapp:+{to_phone}",
                    "Body": body}
            if media_url:
                data["MediaUrl"] = media_url
            try:
                with httpx.Client(timeout=15, transport=_transport) as client:
                    resp = client.post(
                        f"https://api.twilio.com/2010-04-01/Accounts/"
                        f"{config.TWILIO_ACCOUNT_SID}/Messages.json",
                        data=data,
                        auth=(config.TWILIO_ACCOUNT_SID,
                              config.TWILIO_AUTH_TOKEN))
                    resp.raise_for_status()
                mode = "sent"
            except Exception as exc:  # keep the flow alive, like Meta sender
                print(f"[twilio] send failed: {exc}")
                mode = "failed"
        else:
            mode = "mock"
            print(f"[twilio:mock] -> {to_phone}: {body[:300]}")
        db.record_outbox(business_id, to_phone, payload, mode)
        return mode

    def _send_menu(self, business_id, phone, body, options):
        """options: list of (reply_id, label). Renders a numbered text menu
        and remembers the ids so a numeric reply maps back to the flow."""
        lines = [body, "", "Reply with a number:"]
        for i, (_rid, label) in enumerate(options, start=1):
            lines.append(f"{i}) {label}")
        db.set_twilio_pending(business_id, phone, [rid for rid, _ in options])
        self.menu_sent = True
        return self._send(business_id, phone, "\n".join(lines),
                          options=[rid for rid, _ in options])

    # -- flow-facing interface (mirrors whatsapp.py) --------------------------
    def send_text(self, business_id, to_phone, body):
        return self._send(business_id, to_phone, body)

    def send_image(self, business_id, to_phone, link, caption=""):
        url = (link or "").strip()
        if url.startswith("/") and config.PUBLIC_BASE_URL:
            url = config.PUBLIC_BASE_URL.rstrip("/") + url
        if url.startswith("http://") or url.startswith("https://"):
            return self._send(business_id, to_phone, caption, media_url=url)
        # Twilio fetches MediaUrl itself; a relative/localhost link would
        # fail, so degrade to the caption text rather than lose the card.
        return self._send(business_id, to_phone, caption)

    def send_buttons(self, business_id, to_phone, body, buttons):
        return self._send_menu(business_id, to_phone, body,
                               [(bid, title) for bid, title in buttons[:3]])

    def send_list(self, business_id, to_phone, body, button_label, rows,
                  section_title="Options"):
        options = []
        for rid, title, desc in rows:
            label = f"{title} — {desc}" if desc else title
            options.append((rid, label))
        return self._send_menu(business_id, to_phone, body, options)


def handle_twilio_message(form: dict) -> str:
    """Route one Twilio sandbox webhook form post into the flow engine.

    Returns the TwiML for the webhook HTTP response: the flow's replies
    as <Message> elements (empty <Response> when sending via REST API
    or when there is nothing to reply to)."""
    from_raw = form.get("From", "")
    phone = from_raw.removeprefix("whatsapp:").lstrip("+").strip()
    if not phone:
        return EMPTY_TWIML
    name = form.get("ProfileName", "") or ""
    body = (form.get("Body") or "").strip()
    # Content-template replies carry the flow id directly.
    reply_id = (form.get("ButtonPayload") or form.get("ListId") or "").strip()

    # Phase 1 routing: sandbox tests the demo (first) business, same
    # fallback the Meta webhook uses.
    business = db.first_business()
    if business is None:
        return EMPTY_TWIML

    if not reply_id and body.isdigit():
        pending = db.get_twilio_pending(business["id"], phone)
        index = int(body) - 1
        if 0 <= index < len(pending):
            reply_id = pending[index]
        # Out-of-range number: falls through as text -> greeting reset,
        # matching the Meta flow's handling of unrecognised input.

    sender = TwilioSender()
    flow.handle_message(business, phone, name,
                        reply_id=reply_id or None,
                        text=None if reply_id else body,
                        sender=sender)
    if not sender.menu_sent:
        # Turn ended without a menu (e.g. booking confirmation): stale
        # numbers must not re-trigger the previous step.
        db.clear_twilio_pending(business["id"], phone)
    return build_twiml(sender.messages)
