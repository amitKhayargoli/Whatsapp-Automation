"""Owner dashboard — server-rendered HTML, no build step, mobile-friendly.

Login is a single shared password from DASHBOARD_PASSWORD env with a signed
session cookie (Phase 1). Phase 2 replaces this with per-client logins.
"""
import hashlib
import hmac
import html
import json
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

import config
import db
import flow
import storage

router = APIRouter()

CSS = """
* { box-sizing: border-box; }
body { font-family: system-ui, -apple-system, sans-serif; margin: 0;
       background: #f6f7f5; color: #1c2420; }
header { background: #075e54; color: #fff; padding: 14px 16px;
         display: flex; justify-content: space-between; align-items: center;
         flex-wrap: wrap; gap: 8px; }
header h1 { font-size: 18px; margin: 0; }
nav a { color: #d9f2e6; text-decoration: none; margin-left: 14px; font-size: 15px; }
main { max-width: 860px; margin: 0 auto; padding: 16px; }
.card { background: #fff; border-radius: 10px; padding: 14px 16px;
        margin-bottom: 12px; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
.card h2 { margin: 0 0 10px; font-size: 16px; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th, td { text-align: left; padding: 8px 6px; border-bottom: 1px solid #eee;
         vertical-align: top; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 20px;
         font-size: 12px; font-weight: 600; }
.booked { background: #e0f2e9; color: #075e54; }
.done { background: #e8e8e8; color: #555; }
.cancelled { background: #fbe4e4; color: #a33; }
.lead { background: #fff3d6; color: #8a6d00; }
.converted { background: #e0f2e9; color: #075e54; }
button, .btn { background: #128c7e; color: #fff; border: 0; border-radius: 8px;
               padding: 8px 14px; font-size: 14px; cursor: pointer;
               text-decoration: none; display: inline-block; }
button.small { padding: 4px 10px; font-size: 13px; margin-right: 4px; }
button.grey { background: #6b7a72; }
button.red { background: #c0392b; }
input, select, textarea { width: 100%; padding: 9px; border: 1px solid #ccc;
                          border-radius: 8px; font-size: 15px; margin: 4px 0 12px; }
label { font-size: 13px; font-weight: 600; color: #44554c; }
.row { display: flex; gap: 10px; flex-wrap: wrap; }
.row > div { flex: 1 1 140px; }
.switcher a { margin-right: 8px; }
.switcher a.active { font-weight: 700; color: #075e54; }
.muted { color: #6b7a72; font-size: 13px; }
.banner { border-radius: 10px; padding: 12px 16px; margin-bottom: 12px;
          font-size: 14px; }
.banner.error { background: #fbe4e4; color: #7a1f1f; }
.banner.success { background: #e0f2e9; color: #075e54; }
img.thumb { width: 64px; height: 64px; object-fit: cover; border-radius: 8px;
            display: block; }
input[type=file] { padding: 6px; }
@media (max-width: 600px) { th.hide, td.hide { display: none; } }
"""


def _session_token() -> str:
    return hmac.new(config.SESSION_SECRET.encode(), b"owner-session",
                    hashlib.sha256).hexdigest()


def _logged_in(request: Request) -> bool:
    cookie = request.cookies.get("session", "")
    return hmac.compare_digest(cookie, _session_token())


def _page(title: str, body: str, business_slug: str = "") -> HTMLResponse:
    q = f"?business={business_slug}" if business_slug else ""
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title><style>{CSS}</style></head>
<body><header><h1>💬 WhatsApp Bookings</h1>
<nav><a href="/{q}">Bookings</a><a href="/leads{q}">Leads</a>
<a href="/config{q}">Settings</a><a href="/logout">Logout</a></nav></header>
<main>{body}</main></body></html>""")


def _business_or_redirect(request: Request):
    """Returns (business, None) or (None, redirect response)."""
    if not _logged_in(request):
        return None, RedirectResponse("/login", status_code=303)
    slug = request.query_params.get("business", "")
    business = db.get_business_by_slug(slug) if slug else db.first_business()
    if business is None:
        business = db.first_business()
    return business, None


def _switcher(current: dict, path: str) -> str:
    links = []
    for b in db.list_businesses():
        cls = "active" if b["id"] == current["id"] else ""
        links.append(f'<a class="{cls}" href="{path}?business={b["slug"]}">'
                     f'{html.escape(b["name"])}</a>')
    return f'<p class="switcher">{"".join(links)}</p>'


# --- auth ---------------------------------------------------------------------

@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if _logged_in(request):
        return RedirectResponse("/", status_code=303)
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Login</title><style>{CSS}</style></head>
<body><main style="max-width:380px;margin-top:60px"><div class="card">
<h2>Owner login</h2>
<form method="post" action="/login">
<label>Password</label>
<input type="password" name="password" autofocus required>
<button type="submit" style="width:100%">Log in</button>
</form></div></main></body></html>""")


@router.post("/login")
def login(password: str = Form(...)):
    if hmac.compare_digest(password, config.DASHBOARD_PASSWORD):
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie("session", _session_token(), httponly=True,
                        samesite="lax", max_age=60 * 60 * 24 * 30)
        return resp
    return RedirectResponse("/login", status_code=303)


@router.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie("session")
    return resp


# --- bookings -------------------------------------------------------------------

@router.get("/", response_class=HTMLResponse)
def bookings_page(request: Request):
    business, redirect = _business_or_redirect(request)
    if redirect:
        return redirect
    today = datetime.now(ZoneInfo(config.TIMEZONE)).date().isoformat()
    bookings = db.list_bookings(business["id"], today)
    todays = [b for b in bookings if b["date"] == today]
    upcoming = [b for b in bookings if b["date"] > today]

    def table(rows, empty_msg):
        if not rows:
            return f'<p class="muted">{empty_msg}</p>'
        trs = []
        for b in rows:
            actions = ""
            if b["status"] == "booked":
                actions = (
                    f'<form method="post" action="/bookings/{b["id"]}/status"'
                    f' style="display:inline">'
                    f'<input type="hidden" name="business" value="{business["slug"]}">'
                    f'<button class="small" name="status" value="done">Done</button>'
                    f'<button class="small red" name="status" value="cancelled">'
                    f'Cancel</button></form>')
            trs.append(
                f'<tr><td>{b["date"]}<br><strong>{b["time"]}</strong></td>'
                f'<td>{html.escape(b["customer_name"] or "—")}<br>'
                f'<span class="muted">{html.escape(b["phone"])}</span></td>'
                f'<td>{html.escape(b["service_name"])}'
                + (f'<br><span class="muted">with {html.escape(b["staff"])}</span>'
                   if b["staff"] else "")
                + f'</td><td class="hide">NPR {b["price_npr"]:,}</td>'
                f'<td><span class="badge {b["status"]}">{b["status"]}</span></td>'
                f'<td>{actions}</td></tr>')
        return ("<table><tr><th>When</th><th>Customer</th><th>Service</th>"
                '<th class="hide">Price</th><th>Status</th><th></th></tr>'
                + "".join(trs) + "</table>")

    body = (_switcher(business, "/")
            + f'<div class="card"><h2>Today — {html.escape(business["name"])}</h2>'
            + table(todays, "No bookings today yet.")
            + '</div><div class="card"><h2>Upcoming</h2>'
            + table(upcoming, "No upcoming bookings.")
            + "</div>")
    return _page("Bookings", body, business["slug"])


@router.post("/bookings/{booking_id}/status")
def booking_status(request: Request, booking_id: int, status: str = Form(...),
                   business: str = Form("")):
    if not _logged_in(request):
        return RedirectResponse("/login", status_code=303)
    if status in ("done", "cancelled", "booked"):
        db.set_booking_status(booking_id, status)
    return RedirectResponse(f"/?business={business}", status_code=303)


# --- leads ------------------------------------------------------------------------

@router.get("/leads", response_class=HTMLResponse)
def leads_page(request: Request):
    business, redirect = _business_or_redirect(request)
    if redirect:
        return redirect
    leads = db.list_leads(business["id"])
    if leads:
        trs = []
        for lead in leads:
            badge = ('<span class="badge converted">booked</span>'
                     if lead["converted"] else
                     '<span class="badge lead">follow up</span>')
            trs.append(
                f'<tr><td>{html.escape(lead["customer_name"] or "—")}<br>'
                f'<span class="muted">{html.escape(lead["phone"])}</span></td>'
                f'<td>{html.escape(lead["viewed"])}</td>'
                f'<td class="hide muted">{lead["created_at"][:16].replace("T", " ")}</td>'
                f'<td>{badge}</td></tr>')
        content = ("<table><tr><th>Customer</th><th>Viewed</th>"
                   '<th class="hide">When (UTC)</th><th></th></tr>'
                   + "".join(trs) + "</table>")
    else:
        content = '<p class="muted">No leads yet. They appear here when someone browses services on WhatsApp.</p>'
    body = (_switcher(business, "/leads")
            + f'<div class="card"><h2>Leads — {html.escape(business["name"])}</h2>'
            + content + "</div>")
    return _page("Leads", body, business["slug"])


# --- config editor ------------------------------------------------------------------

@router.get("/config", response_class=HTMLResponse)
def config_page(request: Request):
    business, redirect = _business_or_redirect(request)
    if redirect:
        return redirect
    staff = ", ".join(json.loads(business["staff_json"] or "[]"))
    body = _switcher(business, "/config")
    if request.query_params.get("error"):
        body += (f'<div class="banner error">'
                 f'{html.escape(request.query_params["error"])}</div>')
    if request.query_params.get("msg"):
        body += (f'<div class="banner success">'
                 f'{html.escape(request.query_params["msg"])}</div>')
    body += f"""<div class="card"><h2>Business settings</h2>
<form method="post" action="/config/business">
<input type="hidden" name="business_id" value="{business['id']}">
<input type="hidden" name="slug" value="{business['slug']}">
<label>Business name</label>
<input name="name" value="{html.escape(business['name'])}">
<label>Greeting message</label>
<textarea name="greeting" rows="2">{html.escape(business['greeting'])}</textarea>
<label>Location</label>
<input name="location" value="{html.escape(business['location'])}">
<div class="row">
<div><label>Opens</label><input type="time" name="open_time" value="{business['open_time']}"></div>
<div><label>Closes</label><input type="time" name="close_time" value="{business['close_time']}"></div>
<div><label>Slot length (minutes)</label>
<input type="number" name="slot_minutes" value="{business['slot_minutes']}" min="15" step="15"></div>
</div>
<label>Closed weekdays (Mon=0 … Sun=6, comma-separated, blank = open daily)</label>
<input name="closed_weekdays" value="{html.escape(business['closed_weekdays'])}">
<label>Staff (comma-separated, first entry can be "Any …"; blank = no staff step)</label>
<input name="staff" value="{html.escape(staff)}">
<label>Booking confirmation message (blank = default shown as placeholder)</label>
<textarea name="confirmation_template" rows="6"
 placeholder="{html.escape(flow.DEFAULT_CONFIRMATION)}">{html.escape(business.get('confirmation_template') or '')}</textarea>
<p class="muted">Placeholders you can use: {{service}} {{date}} {{time}} {{price}}
{{business}} {{location}} {{name}} {{duration}} {{staff}} — each is replaced
with the booking's details when the confirmation is sent.</p>
<label>Extra text for Location &amp; Hours (optional)</label>
<textarea name="info_extra" rows="2"
 placeholder="e.g. Walk-ins welcome. Free parking nearby.">{html.escape(business.get('info_extra') or '')}</textarea>
<p class="muted">Shown under your location/hours, followed by a photo gallery
of up to 5 services that have a photo URL (below).</p>
<button type="submit">Save settings</button>
</form></div>"""

    categories = {c["id"]: c["name"] for c in db.list_categories(business["id"])}
    services = db.list_services(business["id"], active_only=False)
    rows = []
    for s in services:
        checked = "checked" if s["active"] else ""
        rows.append(f"""<tr><td>{html.escape(categories.get(s['category_id'], ''))}</td>
<td><input name="name_{s['id']}" value="{html.escape(s['name'])}" style="margin:0"></td>
<td><input type="number" name="price_{s['id']}" value="{s['price_npr']}" style="margin:0;width:110px"></td>
<td><input type="number" name="duration_{s['id']}" value="{s['duration_min']}" style="margin:0;width:80px"></td>
<td><input type="url" name="photo_{s['id']}" value="{html.escape(s.get('photo_url') or '')}"
 placeholder="https://…" style="margin:0;min-width:180px"></td>
<td><input type="checkbox" name="active_{s['id']}" {checked} style="width:auto"></td></tr>""")
    cat_options = "".join(
        f'<option value="{cid}">{html.escape(name)}</option>'
        for cid, name in categories.items())
    body += f"""<div class="card"><h2>Services &amp; prices</h2>
<p class="muted">Photo URL: a <strong>publicly reachable</strong> image link
(Meta fetches it when sending — localhost/private links won't work). The photo
is sent when a customer opens that service, and the first 5 service photos
form the gallery under Location &amp; Hours. Leave blank for a text-only card.
Demo services use picsum.photos placeholder photos — replace with real ones.</p>
<form method="post" action="/config/services">
<input type="hidden" name="slug" value="{business['slug']}">
<div style="overflow-x:auto"><table><tr><th>Category</th><th>Service</th><th>Price (NPR)</th>
<th>Minutes</th><th>Photo URL</th><th>Active</th></tr>{''.join(rows)}</table></div>
<p><button type="submit">Save services</button></p></form>
<hr>
<h2>Add a service</h2>
<form method="post" action="/config/services/add" enctype="multipart/form-data">
<input type="hidden" name="business_id" value="{business['id']}">
<input type="hidden" name="slug" value="{business['slug']}">
<div class="row">
<div><label>Category</label><select name="category_id">{cat_options}</select></div>
<div><label>Name</label><input name="name" required></div>
<div><label>Price (NPR)</label><input type="number" name="price_npr" required min="0"></div>
<div><label>Minutes</label><input type="number" name="duration_min" value="60" min="5"></div>
</div>
<label>Photo URL (optional, publicly reachable image link)</label>
<input type="url" name="photo_url" placeholder="https://…">
<label>…or upload a photo (JPG/PNG/WebP, max 5 MB)</label>
<input type="file" name="photo_file" accept="image/jpeg,image/png,image/webp">
<button type="submit">Add service</button></form></div>"""

    # Per-service photo upload (separate forms — cannot nest inside the
    # services form above). Uploading sets photo_url, same as pasting a URL.
    if storage.cloudinary_configured():
        mode_note = ("Uploads go to <strong>Cloudinary</strong> and get a "
                     "public link WhatsApp can fetch.")
    else:
        mode_note = ("Uploads are saved <strong>on this server</strong> "
                     "(demo/dev mode). WhatsApp needs a public image link, "
                     "so for real clients set the Cloudinary values in "
                     "<code>.env</code> — see README.")
    photo_rows = []
    for s in services:
        thumb = (f'<img class="thumb" src="{html.escape(s["photo_url"])}" '
                 f'alt="">' if s.get("photo_url")
                 else '<span class="muted">no photo</span>')
        photo_rows.append(f"""<tr><td>{thumb}</td>
<td>{html.escape(s['name'])}<br><span class="muted">{html.escape(categories.get(s['category_id'], ''))}</span></td>
<td><form method="post" enctype="multipart/form-data"
 action="/config/services/{s['id']}/photo">
<input type="hidden" name="slug" value="{business['slug']}">
<input type="file" name="photo" accept="image/jpeg,image/png,image/webp"
 required style="margin:0 0 6px">
<button type="submit" class="small">Upload photo</button>
</form></td></tr>""")
    body += f"""<div class="card"><h2>Service photos — upload</h2>
<p class="muted">Pick a photo from your phone/computer instead of pasting a
URL. JPG, PNG or WebP, max 5 MB. {mode_note}</p>
<div style="overflow-x:auto"><table><tr><th>Photo</th><th>Service</th>
<th>Upload new photo</th></tr>{''.join(photo_rows)}</table></div></div>"""
    return _page("Settings", body, business["slug"])


@router.post("/config/business")
def save_business(request: Request,
                  business_id: int = Form(...), slug: str = Form(...),
                  name: str = Form(...), greeting: str = Form(""),
                  location: str = Form(""), open_time: str = Form(...),
                  close_time: str = Form(...), slot_minutes: int = Form(...),
                  closed_weekdays: str = Form(""), staff: str = Form(""),
                  confirmation_template: str = Form(""),
                  info_extra: str = Form("")):
    if not _logged_in(request):
        return RedirectResponse("/login", status_code=303)
    staff_list = [s.strip() for s in staff.split(",") if s.strip()]
    db.update_business(business_id, {
        "name": name, "greeting": greeting, "location": location,
        "open_time": open_time, "close_time": close_time,
        "slot_minutes": slot_minutes, "closed_weekdays": closed_weekdays.strip(),
        "staff_json": json.dumps(staff_list),
        "confirmation_template": confirmation_template.strip(),
        "info_extra": info_extra.strip(),
    })
    return RedirectResponse(f"/config?business={slug}", status_code=303)


@router.post("/config/services")
async def save_services(request: Request):
    if not _logged_in(request):
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    slug = form.get("slug", "")
    business = db.get_business_by_slug(slug)
    if business:
        for s in db.list_services(business["id"], active_only=False):
            sid = s["id"]
            if f"name_{sid}" in form:
                db.update_service(sid, {
                    "name": form[f"name_{sid}"],
                    "price_npr": int(form.get(f"price_{sid}", s["price_npr"])),
                    "duration_min": int(form.get(f"duration_{sid}", s["duration_min"])),
                    "photo_url": (form.get(f"photo_{sid}") or "").strip(),
                    "active": 1 if form.get(f"active_{sid}") else 0,
                })
    return RedirectResponse(f"/config?business={slug}", status_code=303)


@router.post("/config/services/add")
async def add_service(request: Request,
                      business_id: int = Form(...), slug: str = Form(...),
                      category_id: int = Form(...), name: str = Form(...),
                      price_npr: int = Form(...), duration_min: int = Form(60),
                      photo_url: str = Form(""),
                      photo_file: UploadFile | None = File(None)):
    if not _logged_in(request):
        return RedirectResponse("/login", status_code=303)
    data = b""
    if photo_file is not None and photo_file.filename:
        data = await photo_file.read(storage.MAX_PHOTO_BYTES + 1)
        try:
            storage.validate_image(photo_file.filename,
                                   photo_file.content_type or "", data)
        except ValueError as exc:
            return RedirectResponse(
                f"/config?business={slug}&error={quote(str(exc))}",
                status_code=303)
    service_id = db.add_service(business_id, category_id, name, price_npr,
                                duration_min, photo_url.strip())
    if data:
        try:
            url = storage.upload_photo(slug, photo_file.filename,
                                       photo_file.content_type or "", data)
            db.update_service(service_id, {"photo_url": url})
        except (ValueError, RuntimeError) as exc:
            return RedirectResponse(
                f"/config?business={slug}&error="
                f"{quote(f'Service added, but the photo failed: {exc}')}",
                status_code=303)
    return RedirectResponse(f"/config?business={slug}", status_code=303)


@router.post("/config/services/{service_id}/photo")
async def upload_service_photo(request: Request, service_id: int,
                               slug: str = Form(""),
                               photo: UploadFile = File(...)):
    if not _logged_in(request):
        return RedirectResponse("/login", status_code=303)
    service = db.get_service(service_id)
    if service is None:
        return RedirectResponse(
            f"/config?business={slug}&error={quote('Service not found.')}",
            status_code=303)
    business = db.get_business_by_slug(slug) or db.first_business()
    biz_slug = business["slug"] if business else slug
    data = await photo.read(storage.MAX_PHOTO_BYTES + 1)
    try:
        url = storage.upload_photo(biz_slug, photo.filename or "",
                                   photo.content_type or "", data)
    except (ValueError, RuntimeError) as exc:
        return RedirectResponse(
            f"/config?business={biz_slug}&error={quote(str(exc))}",
            status_code=303)
    db.update_service(service_id, {"photo_url": url})
    msg = quote(f"Photo updated for {service['name']}.")
    return RedirectResponse(f"/config?business={biz_slug}&msg={msg}",
                            status_code=303)
