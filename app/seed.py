"""Demo seed data.

The spa menu mirrors Kaizah Therapies' publicly published price list so the
demo feels real in pitches. DEMO ONLY — Kaizah is not a client and has not
been contacted. Extra items (Deep Tissue, Shirodhara, Facial) and the whole
salon menu are plausible demo prices, marked as such.

Service photos are picsum.photos placeholders (stable seeded URLs) so the
image card + gallery show in the demo — swap in real photo URLs per service
in the dashboard under Settings.
"""
import json

import db

SPA = {
    "slug": "demo-spa",
    "name": "Demo Spa (Kaizah-style menu)",
    "kind": "spa",
    "greeting": "Namaste! Welcome to our spa. Relax, refresh, rejuvenate.",
    "location": "Jhamsikhel Road, Lalitpur (demo address)",
    "info_extra": "Walk-ins welcome, booking recommended on weekends. (demo text)",
    "open_time": "10:00",
    "close_time": "20:00",
    "closed_weekdays": "",
    "slot_minutes": 60,
    "staff": ["Any therapist", "Sita", "Maya", "Ramesh"],
    "categories": [
        ("Massage", [
            ("Relaxing Massage 60 min", 3400, 60),
            ("Relaxing Massage 90 min", 4400, 90),
            ("Relaxing Massage 120 min", 5500, 120),
            ("Aroma Massage 60 min", 4500, 60),
            ("Aroma Massage 90 min", 5600, 90),
            ("Aroma Massage 120 min", 6700, 120),
            ("Swedish Massage 60 min", 3400, 60),
            ("Swedish Massage 90 min", 4500, 90),
            ("Swedish Massage 120 min", 5600, 120),
            ("Deep Tissue Massage 60 min (demo price)", 4200, 60),
        ]),
        ("Therapies", [
            ("Shirodhara 45 min (demo price)", 3800, 45),
            ("Traditional Nepali Massage 60 min (demo price)", 3600, 60),
            ("Zen Shiatsu 60 min (demo price)", 4000, 60),
        ]),
        ("Facial & Care", [
            ("Glow Facial 60 min (demo price)", 3000, 60),
            ("Herbal Facial 75 min (demo price)", 3500, 75),
        ]),
    ],
}

SALON = {
    "slug": "demo-salon",
    "name": "Demo Salon",
    "kind": "salon",
    "greeting": "Namaste! Welcome to our salon. Look good, feel great.",
    "location": "Jhamsikhel, Lalitpur (demo address)",
    "info_extra": "Free parking nearby. (demo text)",
    "open_time": "10:00",
    "close_time": "20:00",
    "closed_weekdays": "5",  # closed Saturdays (demo)
    "slot_minutes": 30,
    "staff": ["Any stylist", "Anita", "Bikash", "Prerana"],
    "categories": [
        ("Hair", [
            ("Haircut (demo price)", 600, 30),
            ("Haircut + Wash + Styling (demo price)", 1000, 60),
            ("Global Hair Colour (demo price)", 4500, 120),
            ("Balayage (demo price)", 6500, 150),
            ("Keratin Treatment (demo price)", 7000, 150),
        ]),
        ("Nails", [
            ("Manicure (demo price)", 800, 45),
            ("Pedicure (demo price)", 1000, 60),
            ("Gel Nails (demo price)", 1800, 60),
        ]),
        ("Skin", [
            ("Clean-up Facial (demo price)", 1500, 45),
            ("Bridal Makeup Trial (demo price)", 5000, 90),
        ]),
    ],
}


def _demo_photo_url(slug: str, index: int) -> str:
    return f"https://picsum.photos/seed/{slug}-{index}/800/600"


def _seed_business(spec: dict) -> None:
    if db.get_business_by_slug(spec["slug"]):
        return
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO businesses (slug, name, kind, greeting, location, open_time,"
            " close_time, closed_weekdays, slot_minutes, staff_json, info_extra)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (spec["slug"], spec["name"], spec["kind"], spec["greeting"], spec["location"],
             spec["open_time"], spec["close_time"], spec["closed_weekdays"],
             spec["slot_minutes"], json.dumps(spec["staff"]),
             spec.get("info_extra", "")))
        business_id = cur.lastrowid
        index = 0
        for sort, (cat_name, services) in enumerate(spec["categories"]):
            cur = conn.execute(
                "INSERT INTO categories (business_id, name, sort) VALUES (?, ?, ?)",
                (business_id, cat_name, sort))
            category_id = cur.lastrowid
            for name, price, duration in services:
                index += 1
                conn.execute(
                    "INSERT INTO services (business_id, category_id, name, price_npr,"
                    " duration_min, photo_url) VALUES (?, ?, ?, ?, ?, ?)",
                    (business_id, category_id, name, price, duration,
                     _demo_photo_url(spec["slug"], index)))


def _backfill_demo_photos(spec: dict) -> None:
    """Give already-seeded demo DBs the placeholder photos too (only where
    the owner hasn't set a photo themselves)."""
    business = db.get_business_by_slug(spec["slug"])
    if not business:
        return
    for index, service in enumerate(
            db.list_services(business["id"], active_only=False), start=1):
        if not (service.get("photo_url") or "").strip():
            db.update_service(service["id"],
                              {"photo_url": _demo_photo_url(spec["slug"], index)})


def seed_demo_data() -> None:
    _seed_business(SPA)
    _seed_business(SALON)
    _backfill_demo_photos(SPA)
    _backfill_demo_photos(SALON)
