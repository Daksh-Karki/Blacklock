"""Stripe webhook endpoint and event handlers."""

from __future__ import annotations

import logging
import threading
from contextlib import nullcontext
from datetime import datetime, timezone as dt_timezone

import stripe
from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.http import HttpResponse, HttpResponseNotAllowed
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import (
    PricePlan,
    Purchase,
    StripeWebhookEvent,
    SubscriptionRecord,
)

logger = logging.getLogger(__name__)

# SQLite (dev): concurrent webhook threads + one writer → "database is locked". Serialize webhooks.
_SQLITE_WEBHOOK_LOCK = threading.Lock()


def _sget(obj, key, default=None):
    """Dict-style read that works for ``dict`` and Stripe ``StripeObject`` instances."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    try:
        val = obj[key]
    except (KeyError, TypeError):
        try:
            val = getattr(obj, key, default)
        except Exception:  # noqa: BLE001
            return default
    return default if val is None else val


def _stripe_ts_to_dt(value: int | float | None):
    if value is None:
        return None
    return datetime.fromtimestamp(int(value), tz=dt_timezone.utc)


def _customer_email_from_session(session) -> str:
    details = _sget(session, "customer_details") or {}
    if not isinstance(details, dict):
        try:
            details = dict(details)
        except Exception:  # noqa: BLE001
            details = {}
    email = details.get("email") or _sget(session, "customer_email") or ""
    return (email or "")[:320]


def handle_checkout_session_completed(session) -> None:
    session_id = str(_sget(session, "id") or "")
    if not session_id:
        logger.warning("checkout.session.completed without session id")
        return

    if not settings.STRIPE_SECRET_KEY:
        raise RuntimeError("STRIPE_SECRET_KEY is not configured.")
    stripe.api_key = settings.STRIPE_SECRET_KEY

    # Webhook ``data.object`` is often a thin snapshot; retrieve full session for reliable metadata.
    try:
        session = stripe.checkout.Session.retrieve(
            session_id,
            expand=["subscription", "payment_intent"],
        )
    except stripe.error.StripeError as exc:
        logger.warning("Could not retrieve Checkout Session %s: %s", session_id, exc)
        return

    mode = _sget(session, "mode")

    md = _sget(session, "metadata")

    def _mval(m, key):
        if m is None:
            return None
        if isinstance(m, dict):
            return m.get(key)
        return _sget(m, key)

    source = _mval(md, "checkout_source")
    raw_plan = _mval(md, "price_plan_id")

    sub_obj = _sget(session, "subscription") if mode == "subscription" else None
    sub_md = _sget(sub_obj, "metadata") if sub_obj is not None else None

    if not source:
        source = _mval(sub_md, "checkout_source")
    if not raw_plan and sub_md is not None:
        raw_plan = _mval(sub_md, "price_plan_id")

    expected = settings.CHECKOUT_METADATA_SOURCE
    if source != expected:
        logger.info(
            "Ignoring checkout.session.completed (not from this app): session=%s source=%r expected=%r",
            session_id,
            source,
            expected,
        )
        return

    if not raw_plan:
        logger.info(
            "Ignoring checkout.session.completed (no price_plan_id after source match): session=%s",
            session_id,
        )
        return
    try:
        plan_pk = int(raw_plan)
    except (TypeError, ValueError):
        logger.warning("Invalid price_plan_id in session metadata: %r", raw_plan)
        return

    plan = (
        PricePlan.objects.select_related("product")
        .filter(pk=plan_pk, active=True)
        .first()
    )
    if not plan:
        logger.warning("PricePlan %s not found for webhook", plan_pk)
        return

    customer_email = _customer_email_from_session(session)

    if mode == "payment":
        ps = _sget(session, "payment_status") or ""
        if ps == "paid":
            status = Purchase.Status.PAID
        elif ps in ("unpaid", "no_payment_required"):
            status = Purchase.Status.PENDING
        else:
            status = Purchase.Status.FAILED

        paid_at = timezone.now() if status == Purchase.Status.PAID else None
        pi = _sget(session, "payment_intent") or ""
        if isinstance(pi, dict):
            pi = pi.get("id") or ""
        elif pi is not None and not isinstance(pi, str) and _sget(pi, "id"):
            pi = str(_sget(pi, "id"))
        else:
            pi = str(pi) if pi else ""

        Purchase.objects.update_or_create(
            stripe_checkout_session_id=str(_sget(session, "id")),
            defaults={
                "product": plan.product,
                "price_plan": plan,
                "stripe_payment_intent_id": str(pi)[:255],
                "status": status,
                "amount_total_cents": int(_sget(session, "amount_total") or 0),
                "currency": (str(_sget(session, "currency") or plan.currency or "nzd"))[:3],
                "customer_email": customer_email[:254] if customer_email else "",
                "paid_at": paid_at,
            },
        )
        logger.info(
            "Recorded Purchase for Checkout Session %s (plan=%s status=%s)",
            session_id,
            plan_pk,
            status,
        )
        return

    if mode == "subscription":
        sub = _sget(session, "subscription")
        if isinstance(sub, str):
            if not sub:
                logger.warning(
                    "checkout.session.completed subscription mode without subscription id (session=%s)",
                    session_id,
                )
                return
            sub = stripe.Subscription.retrieve(str(sub))
        elif sub is None:
            logger.warning(
                "checkout.session.completed subscription mode without subscription (session=%s)",
                session_id,
            )
            return

        upsert_subscription_from_stripe(sub, plan)
        logger.info(
            "Recorded SubscriptionRecord for Checkout Session %s (plan=%s sub=%s)",
            session_id,
            plan_pk,
            _sget(sub, "id"),
        )
        return

    logger.info("checkout.session.completed ignored mode=%s", mode)


def upsert_subscription_from_stripe(sub, plan: PricePlan) -> None:
    """Persist subscription from a Stripe Subscription object (StripeObject or dict-like)."""
    sid = _sget(sub, "id")
    customer = _sget(sub, "customer")
    status = _sget(sub, "status") or "unknown"
    cpe = _sget(sub, "current_period_end")
    cape = _sget(sub, "cancel_at_period_end")

    SubscriptionRecord.objects.update_or_create(
        stripe_subscription_id=str(sid),
        defaults={
            "product": plan.product,
            "price_plan": plan,
            "stripe_customer_id": str(customer or "")[:255],
            "status": str(status)[:32],
            "current_period_end": _stripe_ts_to_dt(cpe),
            "cancel_at_period_end": bool(cape),
        },
    )


def handle_subscription_updated(sub) -> None:
    sid = _sget(sub, "id")
    if not sid:
        return
    if not SubscriptionRecord.objects.filter(stripe_subscription_id=sid).exists():
        return
    cpe = _sget(sub, "current_period_end")
    SubscriptionRecord.objects.filter(stripe_subscription_id=sid).update(
        status=str(_sget(sub, "status") or "unknown")[:32],
        current_period_end=_stripe_ts_to_dt(cpe),
        cancel_at_period_end=bool(_sget(sub, "cancel_at_period_end")),
    )


def handle_subscription_deleted(sub) -> None:
    sid = _sget(sub, "id")
    if not sid:
        return
    SubscriptionRecord.objects.filter(stripe_subscription_id=sid).update(
        status="canceled",
        cancel_at_period_end=False,
    )


def handle_invoice_payment_failed(invoice) -> None:
    sub_id = _sget(invoice, "subscription")
    if isinstance(sub_id, dict):
        sub_id = sub_id.get("id")
    if not sub_id:
        return
    SubscriptionRecord.objects.filter(stripe_subscription_id=str(sub_id)).update(
        status="past_due",
    )


def handle_invoice_paid(invoice) -> None:
    """Renewals: refresh period end from Stripe."""
    sub_id = _sget(invoice, "subscription")
    if isinstance(sub_id, dict):
        sub_id = sub_id.get("id")
    if not sub_id:
        return
    if not settings.STRIPE_SECRET_KEY:
        return
    stripe.api_key = settings.STRIPE_SECRET_KEY
    sub = stripe.Subscription.retrieve(str(sub_id))
    rec = SubscriptionRecord.objects.filter(stripe_subscription_id=str(sub_id)).first()
    if not rec:
        return
    cpe = _sget(sub, "current_period_end")
    SubscriptionRecord.objects.filter(pk=rec.pk).update(
        status=str(_sget(sub, "status") or rec.status)[:32],
        current_period_end=_stripe_ts_to_dt(cpe),
        cancel_at_period_end=bool(_sget(sub, "cancel_at_period_end")),
    )


def dispatch_stripe_event(event) -> None:
    et = _sget(event, "type")
    data_wrapper = _sget(event, "data")
    data = _sget(data_wrapper, "object")
    if data is None:
        logger.warning("Stripe event missing data.object (type=%s)", et)
        return

    if et == "checkout.session.completed":
        handle_checkout_session_completed(data)
    elif et == "customer.subscription.updated":
        handle_subscription_updated(data)
    elif et == "customer.subscription.deleted":
        handle_subscription_deleted(data)
    elif et == "invoice.payment_failed":
        handle_invoice_payment_failed(data)
    elif et == "invoice.paid":
        handle_invoice_paid(data)
    else:
        logger.debug("Unhandled Stripe event type: %s", et)


@csrf_exempt
def stripe_webhook(request):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    if not settings.STRIPE_WEBHOOK_SECRET:
        return HttpResponse("Webhook signing secret not configured.", status=503)

    payload = request.body
    sig_header = request.META.get("HTTP_STRIPE_SIGNATURE")
    if not sig_header:
        return HttpResponse("Missing Stripe-Signature header.", status=400)

    try:
        event = stripe.Webhook.construct_event(
            payload,
            sig_header,
            settings.STRIPE_WEBHOOK_SECRET,
        )
    except ValueError:
        return HttpResponse("Invalid payload.", status=400)
    except stripe.error.SignatureVerificationError:
        return HttpResponse("Invalid signature.", status=400)

    event_id = _sget(event, "id")
    if not event_id:
        return HttpResponse("Event missing id.", status=400)

    lock_cm = _SQLITE_WEBHOOK_LOCK if connection.vendor == "sqlite" else nullcontext()
    try:
        with lock_cm:
            with transaction.atomic():
                ev, _created = StripeWebhookEvent.objects.get_or_create(
                    event_id=str(event_id),
                    defaults={
                        "event_type": _sget(event, "type") or "",
                        "handled": False,
                    },
                )
                if ev.handled:
                    return HttpResponse(status=200)

                dispatch_stripe_event(event)

                ev.handled = True
                ev.event_type = _sget(event, "type") or ev.event_type
                ev.error_message = ""
                ev.save(update_fields=["handled", "event_type", "error_message"])
    except IntegrityError:
        return HttpResponse(status=200)
    except Exception:
        logger.exception("Webhook processing failed for event %s", event_id)
        return HttpResponse(status=500)

    return HttpResponse(status=200)
