"""Conversation flow engine, driven entirely by per-business config in the DB.

Flow: greeting (buttons) -> category list -> service cards -> Book this ->
date list (next 7 days, closed days skipped) -> time slots (opening hours
minus existing bookings) -> optional staff choice -> confirmation.

Reply IDs encode the step: btn:services, cat:{id}, svc:{id}, book:{id},
date:YYYY-MM-DD, time:HH:MM, staff:{name}. Plain text resets to greeting
(or jumps to services if it mentions menu/price/book).
"""
import json
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import config
import db
import whatsapp

# Transport: Meta Cloud API (whatsapp.py) by default; the Twilio adapter
# swaps in its own sender (numbered text menus) per request. Both expose
# send_text / send_image / send_buttons / send_list with the same shapes.
_sender_var = ContextVar("flow_sender", default=whatsapp)


def _sender():
    return _sender_var.get()


PAGE_SIZE = 9  # Meta list cap is 10 rows; keep one row for "More"
GALLERY_MAX = 5  # photos sent after Location & Hours

# Used when the business hasn't set its own confirmation_template in Settings.
# Placeholders: {service} {date} {time} {price} {business} {location}
#               {name} {duration} {staff}
DEFAULT_CONFIRMATION = (
    "✅ *Booking confirmed!*\n\n"
    "💆 {service}\n"
    "📅 {date} at {time}\n"
    "⏱ {duration} minutes\n"
    "💰 {price} (pay at the {kind}){staff_line}\n"
    "📍 {location}\n\n"
    "See you soon, {name}! Reply anytime to book again."
)


def _now() -> datetime:
    return datetime.now(ZoneInfo(config.TIMEZONE))


def _fmt_price(npr: int) -> str:
    return f"NPR {npr:,}"


def _parse_hhmm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def _staff_list(business: dict) -> list:
    try:
        staff = json.loads(business.get("staff_json") or "[]")
    except json.JSONDecodeError:
        staff = []
    return [s for s in staff if s]


def _closed_weekdays(business: dict) -> set:
    raw = (business.get("closed_weekdays") or "").strip()
    return {int(x) for x in raw.split(",") if x.strip().isdigit()}


# --- slot logic ---------------------------------------------------------------

def available_dates(business: dict, days: int = 7) -> list:
    closed = _closed_weekdays(business)
    today = _now().date()
    result, offset = [], 0
    while len(result) < days and offset < days + 7:
        d = today + timedelta(days=offset)
        if d.weekday() not in closed:
            result.append(d)
        offset += 1
    return result


def available_slots(business: dict, on_date: date, duration_min: int) -> list:
    """Start times (HH:MM) that fit before closing and don't overlap a booking."""
    open_t = _parse_hhmm(business["open_time"])
    close_t = _parse_hhmm(business["close_time"])
    step = max(15, int(business["slot_minutes"]))
    start = datetime.combine(on_date, open_t)
    last_start = datetime.combine(on_date, close_t) - timedelta(minutes=duration_min)
    busy = []
    for b in db.active_bookings_on(business["id"], on_date.isoformat()):
        b_start = datetime.combine(on_date, _parse_hhmm(b["time"]))
        busy.append((b_start, b_start + timedelta(minutes=b["duration_min"])))
    now = _now().replace(tzinfo=None)
    slots, cursor = [], start
    while cursor <= last_start:
        end = cursor + timedelta(minutes=duration_min)
        overlaps = any(cursor < b_end and b_start < end for b_start, b_end in busy)
        if not overlaps and cursor > now:
            slots.append(cursor.strftime("%H:%M"))
        cursor += timedelta(minutes=step)
    return slots


def slot_still_free(business: dict, on_date: date, hhmm: str, duration_min: int) -> bool:
    return hhmm in available_slots(business, on_date, duration_min)


# --- message builders -----------------------------------------------------------

def _send_greeting(business, phone):
    body = (f"{business['greeting']}\n\n"
            f"How can we help you today?")
    _sender().send_buttons(business["id"], phone, body, [
        ("btn:services", "View Services"),
        ("btn:book", "Book Appointment"),
        ("btn:info", "Location & Hours"),
    ])


def _send_info(business, phone):
    closed = _closed_weekdays(business)
    day_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                 "Saturday", "Sunday"]
    closed_text = (", ".join(day_names[d] for d in sorted(closed))
                   if closed else "open every day")
    body = (f"📍 {business['name']}\n{business['location']}\n"
            f"🕙 Open {business['open_time']}–{business['close_time']}"
            f" ({closed_text} closed)" if closed else
            f"📍 {business['name']}\n{business['location']}\n"
            f"🕙 Open {business['open_time']}–{business['close_time']}, every day")
    info_extra = (business.get("info_extra") or "").strip()
    if info_extra:
        body += f"\n\n{info_extra}"
    _sender().send_text(business["id"], phone, body)
    # Gallery: WhatsApp reply buttons cap at 3, so photos ride along with
    # Location & Hours instead of a 4th greeting button.
    photos = [s for s in db.list_services(business["id"])
              if (s.get("photo_url") or "").strip()][:GALLERY_MAX]
    if photos:
        _sender().send_text(business["id"], phone, "📸 A look at our services:")
        for s in photos:
            _sender().send_image(
                business["id"], phone, s["photo_url"].strip(),
                caption=f"*{s['name']}* — {_fmt_price(s['price_npr'])}"
                        f" · {s['duration_min']} min")
    _sender().send_buttons(business["id"], phone, "How can we help you today?", [
        ("btn:services", "View Services"),
        ("btn:book", "Book Appointment"),
    ])


def _send_paged_list(business, phone, body, button_label, rows, more_id_prefix,
                     offset=0, section_title="Options"):
    page = rows[offset:offset + PAGE_SIZE]
    if offset + PAGE_SIZE < len(rows):
        page = page + [(f"{more_id_prefix}:{offset + PAGE_SIZE}",
                        "More options ➡️", "See the rest")]
    _sender().send_list(business["id"], phone, body, button_label, page,
                       section_title=section_title)


def _send_categories(business, phone, name, heading):
    categories = db.list_categories(business["id"])
    db.record_lead(business["id"], phone, name, "viewed service categories")
    rows = []
    for cat in categories:
        count = len(db.list_services(business["id"], cat["id"]))
        rows.append((f"cat:{cat['id']}", cat["name"], f"{count} services"))
    _sender().send_list(business["id"], phone, heading, "Choose category",
                       rows, section_title="Categories")


def _send_services(business, phone, name, category_id, offset=0):
    category = db.get_category(category_id)
    services = db.list_services(business["id"], category_id)
    cat_name = category["name"] if category else "Services"
    db.record_lead(business["id"], phone, name, f"viewed {cat_name}")
    rows = [(f"svc:{s['id']}", s["name"],
             f"{_fmt_price(s['price_npr'])} · {s['duration_min']} min")
            for s in services]
    _send_paged_list(business, phone,
                     f"*{cat_name}* — tap a service for details:",
                     "View services", rows, f"more-svc:{category_id}",
                     offset=offset, section_title=cat_name)


def _send_service_card(business, phone, name, service_id):
    service = db.get_service(service_id)
    if not service or service["business_id"] != business["id"]:
        _send_greeting(business, phone)
        return
    db.record_lead(business["id"], phone, name, f"viewed {service['name']}")
    body = (f"*{service['name']}*\n"
            f"💰 {_fmt_price(service['price_npr'])}\n"
            f"⏱ {service['duration_min']} minutes")
    if service.get("description"):
        body += f"\n\n{service['description']}"
    photo_url = (service.get("photo_url") or "").strip()
    if photo_url:
        # Image first (caption carries the details), then the buttons —
        # WhatsApp button messages can't carry an image header via this API
        # shape without a media upload, so two messages it is.
        _sender().send_image(business["id"], phone, photo_url, caption=body)
        body = f"Book *{service['name']}*?"
    _sender().send_buttons(business["id"], phone, body, [
        (f"book:{service['id']}", "Book this"),
        ("btn:services", "All Services"),
    ])


def _send_dates(business, phone, service):
    today = _now().date()
    rows = []
    for d in available_dates(business):
        label = d.strftime("%a %d %b")
        if d == today:
            label = f"Today, {label}"
        elif d == today + timedelta(days=1):
            label = f"Tomorrow, {label}"
        rows.append((f"date:{d.isoformat()}", label, ""))
    _sender().send_list(
        business["id"], phone,
        f"*{service['name']}* ({_fmt_price(service['price_npr'])})\n"
        f"Which day works for you?",
        "Choose date", rows, section_title="Next 7 days")


def _send_times(business, phone, service, on_date, offset=0):
    slots = available_slots(business, on_date, service["duration_min"])
    if not slots:
        _sender().send_buttons(
            business["id"], phone,
            f"Sorry, we're fully booked on {on_date.strftime('%a %d %b')}. "
            f"Please pick another day.",
            [(f"book:{service['id']}", "Pick another day"),
             ("btn:services", "All Services")])
        return
    rows = [(f"time:{s}", s, "") for s in slots]
    _send_paged_list(
        business, phone,
        f"Available times on {on_date.strftime('%a %d %b')} "
        f"for *{service['name']}*:",
        "Choose time", rows, "more-time", offset=offset,
        section_title="Time slots")


def _send_staff(business, phone):
    staff = _staff_list(business)
    rows = [(f"staff:{s}", s, "") for s in staff]
    _sender().send_list(business["id"], phone,
                       "Any preference for who serves you?",
                       "Choose", rows, section_title="Staff")


def _confirm_booking(business, phone, name, context, staff_choice):
    service = db.get_service(context["service_id"])
    on_date = date.fromisoformat(context["date"])
    hhmm = context["time"]
    if not slot_still_free(business, on_date, hhmm, service["duration_min"]):
        _sender().send_text(
            business["id"], phone,
            "Sorry — that time was just taken. Let me show you what's still free.")
        _send_times(business, phone, service, on_date)
        return {"state": "choosing_time", "context": context}
    staff = "" if staff_choice.lower().startswith("any") else staff_choice
    db.create_booking(business["id"], phone, name, service,
                      context["date"], hhmm, staff)
    db.mark_lead_converted(business["id"], phone)
    _sender().send_text(business["id"], phone,
                       _render_confirmation(business, service, on_date, hhmm,
                                            name, staff))
    return {"state": "start", "context": {}}


def _render_confirmation(business, service, on_date, hhmm, name, staff) -> str:
    template = (business.get("confirmation_template") or "").strip()
    values = {
        "{service}": service["name"],
        "{date}": on_date.strftime("%A, %d %B %Y"),
        "{time}": hhmm,
        "{price}": _fmt_price(service["price_npr"]),
        "{business}": business["name"],
        "{location}": business["location"],
        "{name}": name or "friend",
        "{duration}": str(service["duration_min"]),
        "{staff}": staff,
        "{kind}": business["kind"],
        "{staff_line}": f"\n👤 With: {staff}" if staff else "",
    }
    # Plain replacement (not str.format) so stray braces in a custom
    # template can never crash the confirmation.
    text = template or DEFAULT_CONFIRMATION
    for placeholder, value in values.items():
        text = text.replace(placeholder, value)
    return text


# --- entry point ----------------------------------------------------------------

def handle_message(business: dict, phone: str, name: str,
                   reply_id: str = None, text: str = None,
                   sender=None) -> None:
    token = _sender_var.set(sender or whatsapp)
    try:
        _handle_message(business, phone, name, reply_id=reply_id, text=text)
    finally:
        _sender_var.reset(token)


def _handle_message(business: dict, phone: str, name: str,
                    reply_id: str = None, text: str = None) -> None:
    db.upsert_customer(business["id"], phone, name)
    conv = db.get_conversation(business["id"], phone)
    state, context = conv["state"], dict(conv["context"])

    if reply_id:
        action, _, arg = reply_id.partition(":")
        if action == "btn" and arg == "services":
            _send_categories(business, phone, name,
                             "Here are our services — pick a category:")
            state = "browsing"
        elif action == "btn" and arg == "book":
            _send_categories(business, phone, name,
                             "Let's book you in — pick a category:")
            state = "browsing"
        elif action == "btn" and arg == "info":
            _send_info(business, phone)
            state = "start"
        elif action == "cat":
            _send_services(business, phone, name, int(arg))
            state = "browsing"
        elif action == "more-svc":
            cat_id, _, offset = arg.partition(":")
            _send_services(business, phone, name, int(cat_id), offset=int(offset))
            state = "browsing"
        elif action == "svc":
            _send_service_card(business, phone, name, int(arg))
            state = "browsing"
        elif action == "book":
            service = db.get_service(int(arg))
            if service and service["business_id"] == business["id"]:
                context = {"service_id": service["id"]}
                _send_dates(business, phone, service)
                state = "choosing_date"
            else:
                _send_greeting(business, phone)
                state, context = "start", {}
        elif action == "date" and context.get("service_id"):
            context["date"] = arg
            service = db.get_service(context["service_id"])
            _send_times(business, phone, service, date.fromisoformat(arg))
            state = "choosing_time"
        elif action == "more-time" and context.get("service_id") and context.get("date"):
            service = db.get_service(context["service_id"])
            _send_times(business, phone, service,
                        date.fromisoformat(context["date"]), offset=int(arg))
            state = "choosing_time"
        elif action == "time" and context.get("service_id") and context.get("date"):
            context["time"] = arg
            if _staff_list(business):
                _send_staff(business, phone)
                state = "choosing_staff"
            else:
                result = _confirm_booking(business, phone, name, context, "any")
                state, context = result["state"], result["context"]
        elif action == "staff" and context.get("service_id"):
            result = _confirm_booking(business, phone, name, context, arg)
            state, context = result["state"], result["context"]
        else:
            _send_greeting(business, phone)
            state, context = "start", {}
    else:
        lowered = (text or "").strip().lower()
        if any(word in lowered for word in ("menu", "price", "service", "book")):
            _send_categories(business, phone, name,
                             "Here are our services — pick a category:")
            state, context = "browsing", {}
        elif any(word in lowered for word in ("location", "where", "hour", "open")):
            _send_info(business, phone)
            state, context = "start", {}
        else:
            _send_greeting(business, phone)
            state, context = "start", {}

    db.save_conversation(business["id"], phone, state, context)
