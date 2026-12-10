"""End-to-end flow tests — plain python, no pytest needed.

Run from the app/ directory:  .venv/bin/python tests/test_flow.py
Simulates real Meta webhook payloads against a throwaway database and
checks the mock outbox + DB. Exits non-zero on any failure.
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix="-test.db")
os.environ.pop("WHATSAPP_TOKEN", None)       # force mock mode
os.environ.pop("PHONE_NUMBER_ID", None)
os.environ["WEBHOOK_VERIFY_TOKEN"] = "test-verify"
os.environ["DASHBOARD_PASSWORD"] = "test-pass"
# Photo uploads: local storage into a throwaway dir, no Cloudinary.
UPLOADS_TMP = tempfile.mkdtemp(suffix="-uploads")
os.environ["UPLOADS_DIR"] = UPLOADS_TMP
for _k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY",
           "CLOUDINARY_API_SECRET", "PUBLIC_BASE_URL"):
    os.environ.pop(_k, None)

from fastapi.testclient import TestClient  # noqa: E402

import config  # noqa: E402
import db  # noqa: E402
import flow  # noqa: E402
import storage  # noqa: E402
from main import app  # noqa: E402

FAILURES = []


def check(label, condition):
    print(("PASS " if condition else "FAIL ") + label)
    if not condition:
        FAILURES.append(label)


def payload(phone, name, message, phone_number_id="demo"):
    return {"entry": [{"changes": [{"value": {
        "metadata": {"phone_number_id": phone_number_id},
        "contacts": [{"wa_id": phone, "profile": {"name": name}}],
        "messages": [{"from": phone, **message}],
    }}]}]}


def send_text(client, phone, name, text, pnid="demo"):
    r = client.post("/webhook", json=payload(
        phone, name, {"type": "text", "text": {"body": text}}, pnid))
    assert r.status_code == 200, r.text


def tap(client, phone, name, reply_id, pnid="demo"):
    kind = "button_reply" if reply_id.startswith(("btn:", "book:")) else "list_reply"
    r = client.post("/webhook", json=payload(phone, name, {
        "type": "interactive",
        "interactive": {"type": "button" if kind == "button_reply" else "list",
                        kind: {"id": reply_id, "title": reply_id}},
    }, pnid))
    assert r.status_code == 200, r.text


def outbox_texts(phone):
    texts = []
    for row in db.list_outbox(phone):
        p = row["payload"]
        if p.get("type") == "text":
            texts.append(p["text"]["body"])
        elif p.get("type") == "interactive":
            texts.append(p["interactive"]["body"]["text"])
    return texts


def last_outbox(phone):
    rows = db.list_outbox(phone)
    return rows[-1]["payload"] if rows else {}


def outbox_images(phone):
    return [row["payload"]["image"] for row in db.list_outbox(phone)
            if row["payload"].get("type") == "image"]


def main():
    with TestClient(app) as client:
        # --- webhook verification handshake ---
        r = client.get("/webhook", params={
            "hub.mode": "subscribe", "hub.verify_token": "test-verify",
            "hub.challenge": "12345"})
        check("webhook verify returns challenge", r.status_code == 200 and r.text == "12345")
        r = client.get("/webhook", params={
            "hub.mode": "subscribe", "hub.verify_token": "wrong",
            "hub.challenge": "12345"})
        check("webhook verify rejects bad token", r.status_code == 403)

        spa = db.get_business_by_slug("demo-spa")
        salon = db.get_business_by_slug("demo-salon")
        check("demo spa + salon seeded", spa is not None and salon is not None)
        massage = [c for c in db.list_categories(spa["id"]) if c["name"] == "Massage"][0]
        relaxing60 = [s for s in db.list_services(spa["id"], massage["id"])
                      if s["name"] == "Relaxing Massage 60 min"][0]
        check("Kaizah-style price seeded (3400)", relaxing60["price_npr"] == 3400)

        # --- full booking conversation ---
        phone, name = "9779800000001", "Test Customer"
        send_text(client, phone, name, "Hi")
        greeting = last_outbox(phone)
        buttons = [b["reply"]["id"] for b in
                   greeting["interactive"]["action"]["buttons"]]
        check("greeting has 3 buttons", buttons == ["btn:services", "btn:book", "btn:info"])

        tap(client, phone, name, "btn:services")
        check("categories list sent", "pick a category" in outbox_texts(phone)[-1])

        tap(client, phone, name, f"cat:{massage['id']}")
        rows = last_outbox(phone)["interactive"]["action"]["sections"][0]["rows"]
        check("service cards listed with prices",
              any("NPR 3,400" in (r.get("description") or "") for r in rows))

        check("demo services seeded with placeholder photos",
              relaxing60["photo_url"].startswith("https://picsum.photos/seed/"))
        tap(client, phone, name, f"svc:{relaxing60['id']}")
        images = outbox_images(phone)
        check("service with photo sends image message",
              len(images) == 1 and images[0]["link"] == relaxing60["photo_url"]
              and "Relaxing Massage 60 min" in images[0]["caption"]
              and "NPR 3,400" in images[0]["caption"]
              and "60 minutes" in images[0]["caption"])
        card_buttons = [b["reply"]["id"] for b in
                        last_outbox(phone)["interactive"]["action"]["buttons"]]
        check("Book this buttons follow the image",
              card_buttons == [f"book:{relaxing60['id']}", "btn:services"])

        tap(client, phone, name, f"book:{relaxing60['id']}")
        date_rows = last_outbox(phone)["interactive"]["action"]["sections"][0]["rows"]
        check("date list has 7 days", len(date_rows) == 7)
        chosen_date = flow.available_dates(spa)[1]  # tomorrow-ish, always has slots
        tap(client, phone, name, f"date:{chosen_date.isoformat()}")

        slots = flow.available_slots(spa, chosen_date, relaxing60["duration_min"])
        check("slots generated from opening hours", len(slots) >= 5)
        chosen_time = slots[0]
        tap(client, phone, name, f"time:{chosen_time}")
        check("staff choice offered", "preference" in outbox_texts(phone)[-1])

        tap(client, phone, name, "staff:Sita")
        check("confirmation in mock outbox",
              any("Booking confirmed" in t for t in outbox_texts(phone)))
        bookings = db.list_bookings(spa["id"], chosen_date.isoformat())
        mine = [b for b in bookings if b["phone"] == phone]
        check("booking saved in DB", len(mine) == 1
              and mine[0]["service_name"] == "Relaxing Massage 60 min"
              and mine[0]["time"] == chosen_time
              and mine[0]["staff"] == "Sita"
              and mine[0]["price_npr"] == 3400)
        leads = [l for l in db.list_leads(spa["id"]) if l["phone"] == phone]
        check("lead marked converted after booking",
              len(leads) == 1 and leads[0]["converted"] == 1)

        # --- lead-only path (browses, never books) ---
        phone2, name2 = "9779800000002", "Window Shopper"
        send_text(client, phone2, name2, "menu please")
        tap(client, phone2, name2, f"cat:{massage['id']}")
        tap(client, phone2, name2, f"svc:{relaxing60['id']}")
        leads2 = [l for l in db.list_leads(spa["id"]) if l["phone"] == phone2]
        check("lead recorded for browser who didn't book",
              len(leads2) == 1 and leads2[0]["converted"] == 0
              and "Relaxing Massage" in leads2[0]["viewed"])
        check("no booking for lead-only customer",
              not [b for b in db.list_bookings(spa["id"], "2000-01-01")
                   if b["phone"] == phone2])

        # --- double-booking prevention ---
        check("booked slot no longer offered",
              chosen_time not in flow.available_slots(
                  spa, chosen_date, relaxing60["duration_min"]))
        phone3, name3 = "9779800000003", "Late Booker"
        # Simulate a stale time list: tap the taken slot directly.
        tap(client, phone3, name3, f"book:{relaxing60['id']}")
        tap(client, phone3, name3, f"date:{chosen_date.isoformat()}")
        tap(client, phone3, name3, f"time:{chosen_time}")
        tap(client, phone3, name3, "staff:any")
        check("double-booking rejected with apology",
              any("just taken" in t for t in outbox_texts(phone3)))
        check("no second booking created for same slot",
              len([b for b in db.active_bookings_on(spa["id"], chosen_date.isoformat())
                   if b["time"] == chosen_time]) == 1)

        # --- salon template via phone_number_id routing ---
        db.update_business(salon["id"], {"phone_number_id": "salon-pnid"})
        phone4, name4 = "9779800000004", "Salon Customer"
        send_text(client, phone4, name4, "Hi", pnid="salon-pnid")
        check("salon greeting routed by phone_number_id",
              "salon" in outbox_texts(phone4)[-1].lower())
        hair = [c for c in db.list_categories(salon["id"]) if c["name"] == "Hair"][0]
        tap(client, phone4, name4, f"cat:{hair['id']}", pnid="salon-pnid")
        check("salon services listed", "Hair" in outbox_texts(phone4)[-1])

        # --- gallery under Location & Hours ---
        phone5, name5 = "9779800000005", "Gallery Viewer"
        tap(client, phone5, name5, "btn:info")
        gallery = outbox_images(phone5)
        check("info sends gallery of up to 5 service photos",
              1 <= len(gallery) <= 5
              and all(img["link"].startswith("https://") for img in gallery)
              and all("NPR" in img["caption"] for img in gallery))
        check("info includes seeded extra text",
              any("Walk-ins welcome" in t for t in outbox_texts(phone5)))

        # --- text fallback for a service without a photo ---
        facial = [c for c in db.list_categories(spa["id"])
                  if c["name"] == "Facial & Care"][0]
        no_photo_id = db.add_service(spa["id"], facial["id"],
                                     "Photo-less Test Service", 1234, 30)
        phone6, name6 = "9779800000006", "Fallback Tester"
        tap(client, phone6, name6, f"svc:{no_photo_id}")
        check("service without photo sends no image",
              outbox_images(phone6) == [])
        check("text card fallback shows name and price",
              "Photo-less Test Service" in outbox_texts(phone6)[-1]
              and "NPR 1,234" in outbox_texts(phone6)[-1])

        # --- dashboard ---
        r = client.get("/", follow_redirects=False)
        check("dashboard redirects to login when logged out",
              r.status_code == 303 and "/login" in r.headers["location"])
        r = client.post("/login", data={"password": "wrong"},
                        follow_redirects=False)
        check("wrong password rejected", "/login" in r.headers["location"])
        r = client.post("/login", data={"password": "test-pass"},
                        follow_redirects=False)
        check("login sets session cookie", "session" in r.headers.get("set-cookie", ""))
        r = client.get("/?business=demo-spa")
        check("bookings page shows the booking",
              r.status_code == 200 and "Test Customer" in r.text)
        r = client.get("/leads?business=demo-spa")
        check("leads page shows follow-up lead",
              r.status_code == 200 and "Window Shopper" in r.text)
        r = client.get("/config?business=demo-spa")
        check("config page renders services",
              r.status_code == 200 and "Relaxing Massage 60 min" in r.text)
        check("config page has photo + template fields",
              f'name="photo_{relaxing60["id"]}"' in r.text
              and 'name="confirmation_template"' in r.text
              and 'name="info_extra"' in r.text
              and "{service}" in r.text)
        booking_id = mine[0]["id"]
        client.post(f"/bookings/{booking_id}/status",
                    data={"status": "done", "business": "demo-spa"})
        done = [b for b in db.list_bookings(spa["id"], "2000-01-01")
                if b["id"] == booking_id][0]
        check("mark booking done works", done["status"] == "done")

        # --- dashboard saves photo_url + custom templates ---
        sid = relaxing60["id"]
        client.post("/config/services", data={
            "slug": "demo-spa", f"name_{sid}": relaxing60["name"],
            f"price_{sid}": relaxing60["price_npr"],
            f"duration_{sid}": relaxing60["duration_min"],
            f"photo_{sid}": "https://example.com/spa/relaxing.jpg",
            f"active_{sid}": "on"})
        check("dashboard saves service photo_url",
              db.get_service(sid)["photo_url"]
              == "https://example.com/spa/relaxing.jpg")
        custom_template = ("Dhanyabad {name}! {service} booked at {business} "
                           "on {date} {time}. Pay {price} at {location}.")
        client.post("/config/business", data={
            "business_id": spa["id"], "slug": "demo-spa",
            "name": spa["name"], "greeting": spa["greeting"],
            "location": spa["location"], "open_time": spa["open_time"],
            "close_time": spa["close_time"],
            "slot_minutes": spa["slot_minutes"],
            "closed_weekdays": spa["closed_weekdays"],
            "staff": "Any therapist, Sita, Maya, Ramesh",
            "confirmation_template": custom_template,
            "info_extra": "Custom extra info line."})
        spa_after = db.get_business_by_slug("demo-spa")
        check("dashboard saves confirmation template + info extra",
              spa_after["confirmation_template"] == custom_template
              and spa_after["info_extra"] == "Custom extra info line.")

        # custom template + info extra actually used by the bot
        phone7, name7 = "9779800000007", "Custom Template"
        tap(client, phone7, name7, "btn:info")
        check("custom info extra shown to customer",
              any("Custom extra info line." in t for t in outbox_texts(phone7)))
        tap(client, phone7, name7, f"book:{sid}")
        tap(client, phone7, name7, f"date:{chosen_date.isoformat()}")
        free_slots = flow.available_slots(spa_after, chosen_date, 60)
        tap(client, phone7, name7, f"time:{free_slots[0]}")
        tap(client, phone7, name7, "staff:any")
        expected = (f"Dhanyabad {name7}! Relaxing Massage 60 min booked at "
                    f"{spa['name']} on "
                    f"{chosen_date.strftime('%A, %d %B %Y')} {free_slots[0]}. "
                    f"Pay NPR 3,400 at {spa['location']}.")
        check("custom confirmation template used with placeholders filled",
              expected in outbox_texts(phone7))

        # --- photo upload (local storage mode) ---
        import base64
        png_1x1 = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
            "Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")
        r = client.get("/config?business=demo-spa")
        check("config page has per-service upload form + thumbnail",
              f'action="/config/services/{sid}/photo"' in r.text
              and 'enctype="multipart/form-data"' in r.text
              and 'type="file"' in r.text
              and '<img class="thumb"' in r.text)
        check("health reports local photo storage",
              client.get("/health").json()["photo_storage"] == "local")

        # upload a real PNG to the photo-less service
        r = client.post(f"/config/services/{no_photo_id}/photo",
                        data={"slug": "demo-spa"},
                        files={"photo": ("facial.png", png_1x1, "image/png")},
                        follow_redirects=False)
        uploaded_url = db.get_service(no_photo_id)["photo_url"]
        check("upload redirects back to settings with success message",
              r.status_code == 303 and "msg=" in r.headers["location"])
        check("uploaded photo_url is a local /uploads path",
              uploaded_url.startswith("/uploads/demo-spa/")
              and uploaded_url.endswith(".png"))
        saved = Path(UPLOADS_TMP) / uploaded_url.removeprefix("/uploads/")
        check("uploaded file saved on disk", saved.exists()
              and saved.read_bytes() == png_1x1)
        r = client.get(uploaded_url)
        check("uploaded photo served at /uploads",
              r.status_code == 200 and r.content == png_1x1)

        # bot now sends the uploaded photo as the service image card
        phone8, name8 = "9779800000008", "Upload Viewer"
        tap(client, phone8, name8, f"svc:{no_photo_id}")
        imgs8 = outbox_images(phone8)
        check("bot sends uploaded photo as image card",
              len(imgs8) == 1 and imgs8[0]["link"] == uploaded_url)

        # non-image rejected, photo_url unchanged
        r = client.post(f"/config/services/{no_photo_id}/photo",
                        data={"slug": "demo-spa"},
                        files={"photo": ("notes.txt", b"hello",
                                         "text/plain")},
                        follow_redirects=False)
        check("non-image upload rejected with error message",
              r.status_code == 303 and "error=" in r.headers["location"]
              and db.get_service(no_photo_id)["photo_url"] == uploaded_url)
        r = client.get(r.headers["location"])
        check("rejection error shown on settings page",
              "not a supported image" in r.text)

        # oversize rejected (valid PNG header, >5 MB body)
        big = png_1x1 + b"\0" * (storage.MAX_PHOTO_BYTES + 1)
        r = client.post(f"/config/services/{no_photo_id}/photo",
                        data={"slug": "demo-spa"},
                        files={"photo": ("big.png", big, "image/png")},
                        follow_redirects=False)
        check("oversize upload rejected, photo_url unchanged",
              "error=" in r.headers["location"]
              and "too%20large" in r.headers["location"]
              and db.get_service(no_photo_id)["photo_url"] == uploaded_url)

        # unauthenticated upload blocked
        with TestClient(app) as anon:
            r = anon.post(f"/config/services/{no_photo_id}/photo",
                          data={"slug": "demo-spa"},
                          files={"photo": ("x.png", png_1x1, "image/png")},
                          follow_redirects=False)
            check("upload requires login",
                  r.status_code == 303
                  and "/login" in r.headers["location"]
                  and db.get_service(no_photo_id)["photo_url"]
                  == uploaded_url)

        # PUBLIC_BASE_URL makes local URLs absolute (for deployed servers)
        config.PUBLIC_BASE_URL = "https://bookings.example.com/"
        try:
            abs_url = storage.upload_photo("demo-spa", "a.png",
                                           "image/png", png_1x1)
        finally:
            config.PUBLIC_BASE_URL = ""
        check("PUBLIC_BASE_URL prefixes local upload URL",
              abs_url.startswith(
                  "https://bookings.example.com/uploads/demo-spa/"))

        # --- Cloudinary path, httpx mocked (no network, fake credentials) ---
        import hashlib
        import re as _re

        import httpx
        captured = {}

        def fake_cloudinary(request):
            body = request.content
            captured["url"] = str(request.url)
            captured["body"] = body
            ts = _re.search(rb'name="timestamp"\r\n\r\n(\d+)', body).group(1)
            expected_sig = hashlib.sha1(
                b"folder=whatsapp-spa-salon/demo-spa&timestamp=" + ts
                + b"test-secret").hexdigest()
            captured["signature_ok"] = expected_sig.encode() in body
            return httpx.Response(200, json={
                "secure_url": "https://res.cloudinary.com/testcloud/image/"
                              "upload/v123/whatsapp-spa-salon/demo-spa/abc.jpg"})

        config.CLOUDINARY_CLOUD_NAME = "testcloud"
        config.CLOUDINARY_API_KEY = "test-key"
        config.CLOUDINARY_API_SECRET = "test-secret"
        storage._transport = httpx.MockTransport(fake_cloudinary)
        try:
            cloud_url = storage.upload_photo("demo-spa", "spa.jpg",
                                             "image/jpeg",
                                             b"\xff\xd8\xff" + b"\0" * 100)
        finally:
            storage._transport = None
            config.CLOUDINARY_CLOUD_NAME = ""
            config.CLOUDINARY_API_KEY = ""
            config.CLOUDINARY_API_SECRET = ""
        check("cloudinary upload hits signed API for the cloud",
              captured["url"] == "https://api.cloudinary.com/v1_1/"
                                 "testcloud/image/upload"
              and captured["signature_ok"]
              and b"test-key" in captured["body"]
              and b"whatsapp-spa-salon/demo-spa" in captured["body"])
        check("cloudinary URL returned with fast-loading transformation",
              cloud_url == "https://res.cloudinary.com/testcloud/image/"
                           "upload/w_1200,c_limit,q_auto,f_auto/v123/"
                           "whatsapp-spa-salon/demo-spa/abc.jpg")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S): {FAILURES}")
        sys.exit(1)
    print("All tests passed.")


if __name__ == "__main__":
    main()
