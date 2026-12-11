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
- Outbound: Twilio REST API with basic auth, or mock outbox when no
  credentials are set (same as Meta mock mode).

Sandbox limits: only numbers that sent "join <code>" can chat, sessions last
72 hours, and the sender is Twilio's shared sandbox number. Testing only —
never for real clients.
"""
import base64
import hashlib
import hmac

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


class TwilioSender:
    """Same send_* interface as whatsapp.py, rendered for Twilio sandbox."""

    def __init__(self):
        self.menu_sent = False  # did this turn end with a numbered menu?

    # -- low-level send ------------------------------------------------------
    def _send(self, business_id, to_phone, body, media_url=None, options=None):
        payload = {"channel": "twilio", "type": "media" if media_url else "text",
                   "body": body}
        if media_url:
            payload["media_url"] = media_url
        if options:
            payload["options"] = options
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


def handle_twilio_message(form: dict) -> None:
    """Route one Twilio sandbox webhook form post into the flow engine."""
    from_raw = form.get("From", "")
    phone = from_raw.removeprefix("whatsapp:").lstrip("+").strip()
    if not phone:
        return
    name = form.get("ProfileName", "") or ""
    body = (form.get("Body") or "").strip()
    # Content-template replies carry the flow id directly.
    reply_id = (form.get("ButtonPayload") or form.get("ListId") or "").strip()

    # Phase 1 routing: sandbox tests the demo (first) business, same
    # fallback the Meta webhook uses.
    business = db.first_business()
    if business is None:
        return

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
