"""WhatsApp Cloud API sender.

If WHATSAPP_TOKEN and PHONE_NUMBER_ID are set in the environment, messages
are sent through Meta's Graph API. Otherwise every message is recorded in
the mock outbox table so the full flow is testable locally with no Meta
account. Tokens are never hardcoded.
"""
import json
import urllib.request
import urllib.error

import config
import db


def _send(business_id, to_phone: str, payload: dict) -> str:
    payload = {"messaging_product": "whatsapp", "recipient_type": "individual",
               "to": to_phone, **payload}
    if config.WHATSAPP_TOKEN and config.PHONE_NUMBER_ID:
        url = (f"https://graph.facebook.com/{config.GRAPH_API_VERSION}/"
               f"{config.PHONE_NUMBER_ID}/messages")
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {config.WHATSAPP_TOKEN}",
                     "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as resp:
                resp.read()
            mode = "sent"
        except (urllib.error.URLError, TimeoutError) as exc:  # keep flow alive
            print(f"[whatsapp] send failed: {exc}")
            mode = "failed"
    else:
        mode = "mock"
        print(f"[whatsapp:mock] -> {to_phone}: {json.dumps(payload)[:300]}")
    db.record_outbox(business_id, to_phone, payload, mode)
    return mode


def send_text(business_id, to_phone: str, body: str) -> str:
    return _send(business_id, to_phone,
                 {"type": "text", "text": {"body": body}})


def send_image(business_id, to_phone: str, link: str, caption: str = "") -> str:
    """Image by public URL — Meta fetches the link, so it must be reachable
    from the internet (no localhost/private URLs)."""
    image = {"link": link}
    if caption:
        image["caption"] = caption[:1024]  # Meta caption cap
    return _send(business_id, to_phone, {"type": "image", "image": image})


def send_buttons(business_id, to_phone: str, body: str, buttons: list) -> str:
    """buttons: list of (id, title) — Meta allows max 3 reply buttons."""
    return _send(business_id, to_phone, {
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body},
            "action": {"buttons": [
                {"type": "reply", "reply": {"id": bid, "title": title[:20]}}
                for bid, title in buttons[:3]
            ]},
        },
    })


def send_list(business_id, to_phone: str, body: str, button_label: str,
              rows: list, section_title: str = "Options") -> str:
    """rows: list of (id, title, description) — Meta allows max 10 rows."""
    return _send(business_id, to_phone, {
        "type": "interactive",
        "interactive": {
            "type": "list",
            "body": {"text": body},
            "action": {
                "button": button_label[:20],
                "sections": [{
                    "title": section_title[:24],
                    "rows": [
                        {"id": rid, "title": title[:24],
                         "description": (desc or "")[:72]}
                        for rid, title, desc in rows[:10]
                    ],
                }],
            },
        },
    })
