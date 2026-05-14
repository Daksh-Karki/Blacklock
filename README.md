# Blacklock — Django + jQuery + Stripe Checkout

A small, polished subscription storefront. Each product offers **three billing plans** (one-time, monthly, yearly). Customers pick a plan, hit **Checkout**, and pay through hosted **Stripe Checkout**. Successful payments are recorded in the database via **signed Stripe webhooks** with full idempotency.

> Built as a self-contained Django project. No JS frameworks — just jQuery and modern CSS. Designed to look and behave like a real product page, not a demo.

---

## Tech stack

| Layer    | Choice                                                        |
|----------|---------------------------------------------------------------|
| Backend  | Django 5.2 (Python 3.10+)                                     | 
| DB       | SQLite (dev) — swappable via `DATABASES`                      |
| Frontend | Django templates + jQuery 3.7 (CDN) + custom CSS              |
| Payments | Stripe Checkout (`payment` & `subscription` modes) + Webhooks |
| Config   | `python-dotenv` for environment loading                       |

---

## Quick start

```bash
git clone <repo-url> blacklock
cd blacklock

python -m venv .venv
source .venv/bin/activate            
pip install -r requirements.txt

python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

- App: <http://127.0.0.1:8000/>
- Admin: <http://127.0.0.1:8000/admin/>

---

## Environment variables

| Variable | Purpose |
|---|---|
| `DJANGO_SECRET_KEY` | Django secret key. A dev fallback exists in `settings.py`; **required** in any deployment. |
| `DJANGO_DEBUG` | `True` (default) or `False`. Production must be `False`. |
| `ALLOWED_HOSTS` | Comma-separated hosts. Required when `DJANGO_DEBUG=False`. Defaults to `127.0.0.1,localhost` in DEBUG. |
| `STRIPE_SECRET_KEY` | Server-side Stripe API key (`sk_test_…` / `sk_live_…`). |
| `STRIPE_PUBLISHABLE_KEY` | Publishable key — loaded for future Stripe.js use. |
| `STRIPE_WEBHOOK_SECRET` | Signing secret for `/stripe/webhook/` (`whsec_…`). |
| `SITE_URL` | Public base URL — used for Checkout `success_url` / `cancel_url`. No trailing slash. |
| `CHECKOUT_METADATA_SOURCE` | Optional. Tag stamped on Stripe sessions so webhooks ignore other apps in the same Stripe account. Defaults to `blacklock`. |

`.env` is gitignored. Use `.env.example` as the template.

When `DJANGO_DEBUG=False`, the project automatically enables:

`SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_BROWSER_XSS_FILTER`, `SECURE_CONTENT_TYPE_NOSNIFF`, `X_FRAME_OPTIONS=DENY`, `SECURE_REFERRER_POLICY=same-origin`, and the standard `SECURE_PROXY_SSL_HEADER` for HTTPS-terminating proxies.

---

## Stripe setup

1. **Test mode** in the [Stripe Dashboard](https://dashboard.stripe.com/test/dashboard).
2. **Products** → create at least one product, then add **three Prices** for it:
   - One-time
   - Recurring · monthly
   - Recurring · yearly
3. Copy each `price_…` ID and either:
   - Paste it into the matching `PricePlan` in `/admin/`, **or**
   - Set the `SEED_PRICE_*` env vars and run the seed command (see below).
4. **Webhooks (local)** — install the [Stripe CLI](https://docs.stripe.com/stripe-cli) and run:

   ```bash
   stripe login
   stripe listen --forward-to localhost:8000/stripe/webhook/
   ```

   Copy the printed `whsec_…` into `STRIPE_WEBHOOK_SECRET` in `.env`, then restart `runserver`.

### Webhook events handled

| Event | Action |
|---|---|
| `checkout.session.completed` | Creates **Purchase** (one-time) or **SubscriptionRecord** (recurring). |
| `customer.subscription.updated` | Refreshes status, period end, cancel-at-period-end. |
| `customer.subscription.deleted` | Marks the record `canceled`. |
| `invoice.payment_failed` | Marks subscription `past_due`. |
| `invoice.paid` | Refreshes period end on renewals. |

Every event is **deduplicated** through `StripeWebhookEvent` (Stripe `event.id` is `unique=True`). Replays are safe.

---

## Sample data

**Option A — Admin:** add a Product and three `PricePlan` rows (`one_time`, `monthly`, `yearly`).

**Option B — Seed command:** set six env vars in `.env` (Stripe Price IDs from your Dashboard):

```env
SEED_PRICE_STARTER_ONETIME=price_...
SEED_PRICE_STARTER_MONTHLY=price_...
SEED_PRICE_STARTER_YEARLY=price_...
SEED_PRICE_PRO_ONETIME=price_...
SEED_PRICE_PRO_MONTHLY=price_...
SEED_PRICE_PRO_YEARLY=price_...
```

Then:

```bash
python manage.py seed_blacklock_demo            # idempotent
python manage.py seed_blacklock_demo --force    # re-apply plan amounts/IDs
```

---

## Project layout

```
.
├── config/                            # Django project (settings / URLs / ASGI)
│   ├── settings.py                    # env-loaded; auto-hardens when DEBUG=False
│   └── urls.py                        # mounts checkout app + admin
├── checkout/
│   ├── models.py                      # Product, PricePlan, Purchase, SubscriptionRecord, StripeWebhookEvent
│   ├── views.py                       # home + create_checkout_session (JSON POST)
│   ├── urls.py                        # /, /checkout/..., /stripe/webhook/
│   ├── admin.py                       # full admin with inlines, search, filters
│   ├── webhooks.py                    # signed endpoint + handlers + idempotency
│   ├── services/
│   │   └── stripe_checkout.py         # Stripe Session creation (payment vs subscription)
│   ├── management/commands/
│   │   └── seed_blacklock_demo.py     # sample products
│   ├── migrations/                    # 0001_initial, 0002_purchases_subs_webhookevents
│   └── templates/
│       ├── base.html                  # nav, footer, button & toast styles
│       ├── home.html                  # hero, features, pricing, FAQ
│       └── checkout/
│           ├── success.html
│           └── cancel.html
├── manage.py
├── requirements.txt
├── .env.example
└── README.md
```

---

## Database schema

| Model | Purpose | Notable fields / constraints |
|---|---|---|
| `Product` | Catalog item | `name`, `description`, `active`, optional `stripe_product_id` |
| `PricePlan` | Per-product tier | `plan_type` (`one_time` / `monthly` / `yearly`), `currency`, `amount_cents`, `stripe_price_id`. **UniqueConstraint(`product`, `plan_type`)**. |
| `Purchase` | One row per **one-time** Checkout Session | `stripe_checkout_session_id` (unique), `status`, `amount_total_cents`, `paid_at`, FK `product` / `price_plan` (`PROTECT`). |
| `SubscriptionRecord` | One row per **subscription** | `stripe_subscription_id` (unique), `status`, `current_period_end`, `cancel_at_period_end`, FK `product` / `price_plan` (`PROTECT`). |
| `StripeWebhookEvent` | Idempotency log | `event_id` (unique), `event_type`, `handled`, `error_message`. |

All FKs use `on_delete=PROTECT` on the financial models so deleting a `Product` or `PricePlan` cannot silently orphan a paid record.

---

## Frontend / UX

- **Plan switcher** — three pills per product (One-time / Monthly / Yearly). The selection is rendered as a **sliding orange spotlight** that animates `left/top/width/height` in sync with the active pill (with a `prefers-reduced-motion` fallback).
- **Animated price panel** — when the plan changes, the price text fades-out, swaps, and fades-in.
- **Hero** with gradient orbs, dual CTAs, and a signal strip.
- **FAQ** with `<details>` items, animated `+` ↔ `×` indicator.
- **Footer** with brand mark, contact, location, and legal links.
- **Pill-shaped buttons** (Inter 600), brand orange gradient with proper hover (`background` re-declared on hover so the orange doesn't get masked by the secondary hover background).
- **Responsive**: 1200 / 900 / 640 / 480 / 380 breakpoints. No horizontal scroll on mobile. Hero CTAs and the price-row stack at narrow widths.

All interactivity is jQuery (no frameworks):

- Plan selection (`.plan-pill` click → `setPlan`).
- Spotlight repositioning on plan change and `window.resize` (debounced).
- Checkout AJAX (`POST /checkout/create-session/`) with `X-CSRFToken` from the cookie via `$.ajaxSetup`.

---

## Security notes

- **No price trust on the client.** Checkout accepts only `price_plan_id`. The server resolves the plan, reads the Stripe Price ID from the database, and creates the session.
- **CSRF** — `create_checkout_session` is CSRF-protected. jQuery sends `X-CSRFToken` from the `csrftoken` cookie on every unsafe request.
- **Stripe signature verification** — `/stripe/webhook/` validates `Stripe-Signature` against `STRIPE_WEBHOOK_SECRET`. The route is `@csrf_exempt` (Stripe does not send Django CSRF tokens) but otherwise rejects untrusted requests.
- **Idempotency** — `StripeWebhookEvent.event_id` is unique; replays return `200` without re-processing.
- **Multi-tenant safety** — every Checkout Session created by this app is stamped with `metadata.checkout_source = CHECKOUT_METADATA_SOURCE` (default `blacklock`). The webhook ignores any `checkout.session.completed` whose source doesn't match — so unrelated activity in the same Stripe account (other apps, payment links, pen tests) cannot create rows here.
- **Concurrent SQLite writes** — webhooks are serialized with a process-level lock when the DB vendor is `sqlite`, plus a 30-second SQLite `timeout`. Production deployments should use Postgres / MySQL and can drop the lock.
- **Production headers** — when `DJANGO_DEBUG=False`, secure cookies + clickjacking + referrer headers + HTTPS proxy header are enabled automatically.
- Stripe keys never reach the browser; `.env` is gitignored.

---

## Automated tests

```bash
python manage.py test checkout -v 2
```

`checkout/tests.py` covers **34 cases** across:

- **Models** — `__str__`, the `UniqueConstraint` on `(product, plan_type)`, and FK behaviour.
- **Pages** — home renders products, hides inactive ones, shows the empty state, plus success/cancel pages.
- **`create_checkout_session` view** — JSON parsing, missing/invalid `price_plan_id`, missing Stripe key (503), unknown / inactive plan (404), invalid `stripe_price_id` (400), Stripe error surfacing, and the happy paths for **payment** vs **subscription** mode (verifying the right `mode`, `line_items`, and `metadata` are sent).
- **Webhooks** — wrong method, missing signature header, missing webhook secret, invalid payload, invalid signature, **idempotency** (replay returns 200 without duplicate rows), wrong `checkout_source` ignored, payment session → `Purchase`, subscription session → `SubscriptionRecord`, and the `customer.subscription.updated` / `customer.subscription.deleted` / `invoice.payment_failed` handlers.
- **Seed command** — warns without env vars, creates products with env vars, idempotent re-runs.

Stripe is mocked end-to-end; the suite never hits the network.

---

## Manual test plan

1. **One-time purchase**
   - On `/`, click **One-time** then **Checkout**.
   - Pay with `4242 4242 4242 4242`, any future expiry, any CVC.
   - Land on `/checkout/success/`.
   - In `/admin/checkout/purchase/` — a new row appears with `status=paid` and the matching session ID.
2. **Subscription**
   - Click **Monthly** then **Checkout**, complete payment.
   - In `/admin/checkout/subscriptionrecord/` — a row appears with `status=active` and a `current_period_end`.
3. **Cancel flow**
   - Start checkout, click the back arrow / dismiss the Stripe page.
   - Land on `/checkout/cancel/`. No DB rows created.
4. **Webhook idempotency**
   - With `stripe listen` running, trigger `stripe trigger checkout.session.completed` twice.
   - `/admin/checkout/stripewebhookevent/` shows one row per event id; subsequent deliveries return `200` without re-writing.
5. **Validation**
   - `POST /checkout/create-session/` without a body → `400 Invalid JSON body.`
   - With `price_plan_id=999999` → `404 Price plan not found.`
   - With a plan whose `stripe_price_id` is empty → `400 This plan needs a real Stripe Price ID …`.

---
