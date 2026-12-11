# WhatsApp Automation for Spas & Salons — Phase 1

One FastAPI backend that runs a WhatsApp booking bot for spas and salons
(same template for both): greeting → service categories → service cards with
photo, price/duration → pick date → pick time slot → optional staff choice →
confirmation. Bookings and leads land in a simple owner dashboard, and the
bot's wording and service photos are customisable there (see below).

**Status: Phase 1 MVP, mock mode.** No real WhatsApp number is connected yet
and nobody has been contacted. The seeded "Demo Spa" menu mirrors Kaizah
Therapies' publicly published prices so demos feel real — Kaizah is **not**
a client. Extra spa items and the whole salon menu are demo prices, marked
as such. Client pricing for this automation is not set yet.

## Run locally

```bash
cd app
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # set DASHBOARD_PASSWORD at minimum
.venv/bin/uvicorn main:app --reload --port 8000
```

- Dashboard: http://localhost:8000 (login with `DASHBOARD_PASSWORD`)
- Health check: http://localhost:8000/health — shows `"whatsapp_mode": "mock"`
  until real Meta credentials are set.
- The SQLite DB (`app.db`) is created and seeded with the demo spa + demo
  salon on first start. Delete `app.db` to reset the demo.

## Simulate a WhatsApp conversation (no Meta account needed)

In mock mode, outbound messages are printed to the server log and stored in
the `outbox` table instead of being sent. Simulate an incoming message:

```bash
curl -X POST localhost:8000/webhook -H 'Content-Type: application/json' -d '{
  "entry": [{"changes": [{"value": {
    "metadata": {"phone_number_id": "demo"},
    "contacts": [{"wa_id": "9779811111111", "profile": {"name": "Demo User"}}],
    "messages": [{"from": "9779811111111", "type": "text",
                  "text": {"body": "Hi"}}]
  }}]}]}'
```

Button/list taps use `"type": "interactive"` with a `button_reply` or
`list_reply` id (`btn:services`, `cat:{id}`, `svc:{id}`, `book:{id}`,
`date:YYYY-MM-DD`, `time:HH:MM`, `staff:{name}`). See `tests/test_flow.py`
for a complete simulated conversation.

Run the tests (full booking, image cards + gallery, lead-only path,
double-booking prevention, salon routing, dashboard, custom templates):

```bash
.venv/bin/python tests/test_flow.py
```

## Customising responses & images (dashboard → Settings)

Everything below is per-business and editable in the dashboard — no code:

- **Greeting message** — first thing a customer sees.
- **Booking confirmation message** — your own wording, with placeholders
  `{service}` `{date}` `{time}` `{price}` `{business}` `{location}`
  `{name}` `{duration}` `{staff}` replaced with the booking's details.
  Leave blank to use the default (shown as the field's placeholder).
- **Extra text for Location & Hours** — e.g. parking, walk-ins, offers;
  shown under the location/hours.
- **Service photos** — two ways, both in Settings: **upload** a photo in
  *Service photos — upload* (pick from phone/computer; JPG/PNG/WebP, max
  5 MB; thumbnail preview shown), or paste a **Photo URL** in
  *Services & prices* (also in the add-a-service form, which accepts an
  upload too). Either way the result is stored as the service's photo URL.
  When a customer opens that service, the bot sends the photo with a caption
  (name, price, duration) followed by the *Book this* buttons. No photo =
  text-only card. **The photo URL must be publicly reachable** — Meta
  fetches the image itself when sending, so localhost/private links won't
  work. See "Photo uploads & storage" below.
- **Gallery** — WhatsApp reply buttons max out at 3, so there's no separate
  Gallery button: tapping **Location & Hours** sends the info, then up to
  **5 service photos** (the first five active services that have a photo
  URL, with name/price captions), then the View Services / Book buttons.
  Control the gallery by choosing which services get photos and their order.

Demo services are seeded with picsum.photos placeholder photos so the image
card and gallery show immediately — replace them with real photos per client.

## Photo uploads & storage

Uploading works in two modes, chosen automatically by `.env`
(`/health` shows which: `"photo_storage": "cloudinary"` or `"local"`):

- **Cloudinary (recommended for real clients)** — if
  `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY` and
  `CLOUDINARY_API_SECRET` are set, uploads go to Cloudinary (folder
  `whatsapp-spa-salon/{business}`) and the stored URL is a public CDN link
  with width capped at 1200px and auto quality/format, so WhatsApp cards
  load fast. This is the mode to use once a real number is connected.
- **Local (demo/dev)** — with no Cloudinary values, uploads are saved under
  `app/uploads/{business}/` and served at `/uploads/...`. Fine for trying
  the dashboard locally, but **WhatsApp cannot fetch localhost/relative
  URLs**, so customers would not see the photo. If you deploy the app
  publicly and want to keep local storage, set
  `PUBLIC_BASE_URL=https://your-domain` (no trailing slash) so stored URLs
  are absolute — note photos then live on the server's disk (back them up;
  on Railway/Render they need a persistent volume, same as SQLite).

### Amit's steps: free Cloudinary account

1. Sign up free at [cloudinary.com](https://cloudinary.com) (no card needed
   for the free tier).
2. After login you land on the Cloudinary **Console/Dashboard**. Your
   **Cloud name**, **API Key** and **API Secret** are shown there (under
   "Product Environment Credentials" / API Keys — click the eye icon to
   reveal the secret).
3. Put the three values in `.env` on the server (never in chat, never in
   git):

   ```
   CLOUDINARY_CLOUD_NAME=your-cloud-name
   CLOUDINARY_API_KEY=...
   CLOUDINARY_API_SECRET=...
   ```

4. Restart the app and check `/health` shows
   `"photo_storage": "cloudinary"`. Upload a photo in Settings → it should
   appear in your Cloudinary Media Library under
   `whatsapp-spa-salon/{business}`.

## Twilio Sandbox testing (while Meta verification is pending)

Meta locked the business account until business verification completes
(error 131031), so the same flow can be tested end-to-end through Twilio's
free WhatsApp Sandbox. The adapter (`twilio_adapter.py`, `POST
/twilio/webhook`) reuses the identical flow engine and demo spa config;
menus render as numbered text ("Reply with a number: 1) View Services …")
because sandbox buttons need pre-approved content templates. Service
photos are sent as media messages. Without Twilio credentials it runs in
mock mode (outbox only), like Meta mode.

**Replies are delivered as TwiML in the webhook response** — one
`<Message>` per flow message, `<Media>` for photos. This matters:
Limited trial accounts **cannot send free-form WhatsApp via the REST
API** (Twilio error **21654 "ContentSid Required"** — only pre-approved
templates), so API sends silently fail on trial and the customer gets
no reply. TwiML replies to an inbound message work on trial. After
**upgrading** the Twilio account, free-form API sends unlock; set
`TWILIO_SEND_VIA_API=1` to switch delivery to the REST API (webhook
response is then an empty `<Response>`). Leave it unset on trial.

### Amit's steps: free Twilio sandbox

1. Create a free account at twilio.com (no card needed for the sandbox).
2. Console → **Messaging → Try it out → Send a WhatsApp message**. Note the
   sandbox number (usually **+1 415 523 8886**) and your join code
   (looks like `join two-words`).
3. From your phone's WhatsApp, send that exact `join <code>` message to the
   sandbox number. Wait for Twilio's confirmation reply.
4. On the same sandbox page, under **Sandbox settings**, set
   "When a message comes in" to
   `https://whatsapp-spa-salon.onrender.com/twilio/webhook` with method
   **POST**, and save.
5. Copy **Account SID** and **Auth Token** from the Twilio Console home
   page into Render → Environment (`TWILIO_ACCOUNT_SID`,
   `TWILIO_AUTH_TOKEN`; `TWILIO_WHATSAPP_FROM=+14155238886`) and your local
   `.env`. Never paste them in chat or commit them. Render redeploys;
   check `/health` shows `"twilio_mode": "live"`.
6. Message the sandbox number **hi** from your phone — the bot replies with
   the spa greeting as a numbered menu. Reply with numbers to walk the
   whole booking flow.

Sandbox limits: only numbers that sent the join code can chat, each join
lasts 72 hours (re-send the join code to renew), and the sender is
Twilio's shared number with a sandbox banner. Testing only — never for
real clients. Optional hardening: set `TWILIO_VALIDATE_SIGNATURE=1` to
verify Twilio's `X-Twilio-Signature` header on the webhook (default off
for sandbox setup ease).


## Connect a real WhatsApp number (later — Amit's steps)

1. Create a Meta developer account at developers.facebook.com and a Meta
   app (type: Business). Add the **WhatsApp** product to the app.
2. In WhatsApp → API Setup, Meta gives you a test number plus a temporary
   access token and the **Phone Number ID**. For a real client number, add
   it under WhatsApp → Phone Numbers (the number must not be registered on
   the regular WhatsApp app; the business verifies it by SMS/call code).
3. Create a **permanent token**: Meta Business Settings → System Users →
   create a system user, assign the app + WhatsApp account, generate a
   token with `whatsapp_business_messaging` permission.
4. Deploy this app somewhere public with HTTPS (see below), then in
   WhatsApp → Configuration set the webhook:
   - Callback URL: `https://your-domain/webhook`
   - Verify token: the same string as `WEBHOOK_VERIFY_TOKEN` in `.env`
   - Subscribe to the `messages` webhook field.
5. Put the real values in `.env` on the server (never in chat, never in git):
   `WHATSAPP_TOKEN=...`, `PHONE_NUMBER_ID=...`, and restart. `/health`
   should now show `"whatsapp_mode": "live"`.
6. Message the number from your phone — the bot should greet you.

Notes: Meta charges per business-initiated template conversation; replies
inside the 24-hour window after a customer messages you are the cheap part.
Check Meta's current Nepal pricing before quoting clients. Each client's
number needs its own Meta business portfolio (WABA) — Phase 2 adds the
Embedded Signup flow so clients connect their own numbers.

## Deploy (any small host)

The app is a single process + SQLite file, so the cheapest options work:

- **VPS** (e.g. Hetzner/DigitalOcean ~$5/mo): clone the code, create the
  venv, run `uvicorn main:app --host 127.0.0.1 --port 8000` under systemd,
  put Caddy or nginx in front for HTTPS.
- **Railway / Render**: point them at this folder, start command
  `uvicorn main:app --host 0.0.0.0 --port $PORT`, set the `.env` values as
  environment variables. Note: SQLite needs a persistent disk/volume on
  these platforms, or bookings reset on redeploy.

Set a strong `DASHBOARD_PASSWORD` and `SESSION_SECRET` in production.

## How it works / file layout

| File | What it does |
|---|---|
| `main.py` | FastAPI app: `GET/POST /webhook`, `POST /twilio/webhook`, `/health`, dashboard routes |
| `twilio_adapter.py` | Twilio Sandbox sender (numbered text menus) + webhook routing into the flow |
| `flow.py` | Conversation engine (config-driven), slot/date logic, double-booking guard |
| `whatsapp.py` | Outbound sender: Graph API when env tokens set, mock outbox otherwise |
| `storage.py` | Service photo uploads: Cloudinary when configured, local `uploads/` otherwise |
| `db.py` | SQLite schema + queries (every table carries `business_id`) |
| `seed.py` | Demo spa (Kaizah-style menu) + demo salon |
| `dashboard.py` | Owner dashboard HTML: bookings, leads, settings/config editor |
| `config.py` | Env vars + `.env` loading |
| `tests/test_flow.py` | Simulated-conversation tests |

Per-business config (name, greeting, confirmation template, info text,
location, hours, closed days, slot length, staff, categories,
services/prices/photos) lives in the DB and is editable in the dashboard
under **Settings** — onboarding a new spa/salon is config, not code. New
columns are added to existing databases automatically on startup. Webhook routing already matches on Meta `phone_number_id`
(falling back to the first business in Phase 1).

Known Phase 1 simplifications: one shared dashboard password (not per-client
logins); slot conflicts are business-wide rather than per-therapist; no
reminders or Nepali replies yet.

## Phase 2 (next)

- Multi-tenant routing enforced by `phone_number_id` + Embedded Signup so
  each client connects their own number
- Per-client dashboard logins + admin view
- Onboarding form (services/prices/photos/hours) targeting < 1 hour/client
- Phase 3: reminders, follow-up status, Nepali + English, QR codes
