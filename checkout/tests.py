"""Automated tests for the Blacklock checkout app.

Covers:
- Models: creation, ``__str__`` and the ``UniqueConstraint`` on ``PricePlan``.
- Views: ``home`` renders, ``create_checkout_session`` validation + happy path.
- Webhooks: signature verification, idempotency, dispatch into the right model
  for payment vs subscription, and the subscription update/delete/payment-failed
  handlers.
- ``seed_blacklock_demo`` management command.

Stripe is mocked end-to-end so the suite never touches the network.
"""

from __future__ import annotations

import json
from io import StringIO
from unittest.mock import MagicMock, patch

import stripe
from django.core.management import call_command
from django.db import IntegrityError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from checkout.models import (
    PricePlan,
    Product,
    Purchase,
    StripeWebhookEvent,
    SubscriptionRecord,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_product_with_plans(name: str = "Test Product"):
    """Create a product with all three plan types and real-looking Stripe ids."""
    product = Product.objects.create(name=name, description="desc", active=True)
    one_time = PricePlan.objects.create(
        product=product,
        plan_type=PricePlan.PlanType.ONE_TIME,
        currency="nzd",
        amount_cents=4900,
        stripe_price_id="price_one_time_123",
        active=True,
    )
    monthly = PricePlan.objects.create(
        product=product,
        plan_type=PricePlan.PlanType.MONTHLY,
        currency="nzd",
        amount_cents=1200,
        stripe_price_id="price_monthly_123",
        active=True,
    )
    yearly = PricePlan.objects.create(
        product=product,
        plan_type=PricePlan.PlanType.YEARLY,
        currency="nzd",
        amount_cents=9900,
        stripe_price_id="price_yearly_123",
        active=True,
    )
    return product, one_time, monthly, yearly


def make_checkout_event(
    *,
    session_id: str = "cs_test_session_1",
    mode: str = "payment",
    price_plan_id: int,
    payment_intent_id: str = "pi_test_1",
    payment_status: str = "paid",
    subscription_id: str | None = None,
    source: str = "blacklock",
    customer_email: str = "buyer@example.com",
    amount_total_cents: int = 4900,
    currency: str = "nzd",
    event_id: str = "evt_test_1",
):
    """Build a Stripe ``checkout.session.completed`` event payload (dict-shaped)."""
    session: dict = {
        "id": session_id,
        "mode": mode,
        "payment_status": payment_status,
        "amount_total": amount_total_cents,
        "currency": currency,
        "customer_details": {"email": customer_email},
        "metadata": {
            "checkout_source": source,
            "price_plan_id": str(price_plan_id),
        },
    }
    if mode == "payment":
        session["payment_intent"] = payment_intent_id
    if mode == "subscription":
        session["subscription"] = subscription_id or "sub_test_1"

    return {
        "id": event_id,
        "type": "checkout.session.completed",
        "data": {"object": session},
    }


def make_subscription_object(
    *,
    sub_id: str = "sub_test_1",
    customer: str = "cus_test_1",
    status: str = "active",
    current_period_end: int = 1_900_000_000,
    cancel_at_period_end: bool = False,
    price_plan_id: int | None = None,
):
    metadata: dict = {"checkout_source": "blacklock"}
    if price_plan_id is not None:
        metadata["price_plan_id"] = str(price_plan_id)
    return {
        "id": sub_id,
        "customer": customer,
        "status": status,
        "current_period_end": current_period_end,
        "cancel_at_period_end": cancel_at_period_end,
        "metadata": metadata,
    }


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class ModelTests(TestCase):
    def test_product_str(self):
        product = Product.objects.create(name="Blacklock Pro")
        self.assertEqual(str(product), "Blacklock Pro")

    def test_priceplan_str_uses_display_name(self):
        product = Product.objects.create(name="Blacklock Pro")
        plan = PricePlan.objects.create(
            product=product,
            plan_type=PricePlan.PlanType.MONTHLY,
            amount_cents=1200,
            stripe_price_id="price_x",
        )
        self.assertEqual(str(plan), "Blacklock Pro — Monthly subscription")

    def test_priceplan_unique_per_product_plan_type(self):
        product = Product.objects.create(name="Dup")
        PricePlan.objects.create(
            product=product,
            plan_type=PricePlan.PlanType.ONE_TIME,
            amount_cents=100,
            stripe_price_id="price_a",
        )
        with self.assertRaises(IntegrityError):
            PricePlan.objects.create(
                product=product,
                plan_type=PricePlan.PlanType.ONE_TIME,
                amount_cents=200,
                stripe_price_id="price_b",
            )

    def test_purchase_and_subscription_str(self):
        product, one_time, monthly, _ = make_product_with_plans("X")
        purchase = Purchase.objects.create(
            stripe_checkout_session_id="cs_1",
            product=product,
            price_plan=one_time,
            status=Purchase.Status.PAID,
        )
        sub = SubscriptionRecord.objects.create(
            stripe_subscription_id="sub_1",
            product=product,
            price_plan=monthly,
            status="active",
        )
        self.assertIn("cs_1", str(purchase))
        self.assertIn("sub_1", str(sub))


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


class PageRenderTests(TestCase):
    def test_home_renders_with_products(self):
        product, *_ = make_product_with_plans("Visible Product")
        resp = self.client.get(reverse("home"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Visible Product")
        self.assertContains(resp, "Blacklock")

    def test_home_handles_no_products(self):
        resp = self.client.get(reverse("home"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Plans coming soon")

    def test_inactive_products_hidden(self):
        product, *_ = make_product_with_plans("Active")
        Product.objects.create(name="Hidden", active=False)
        resp = self.client.get(reverse("home"))
        self.assertContains(resp, "Active")
        self.assertNotContains(resp, "Hidden")

    def test_success_and_cancel_render(self):
        ok = self.client.get(reverse("checkout_success"))
        self.assertEqual(ok.status_code, 200)
        self.assertContains(ok, "Thank you")

        cancel = self.client.get(reverse("checkout_cancel"))
        self.assertEqual(cancel.status_code, 200)
        self.assertContains(cancel, "Checkout canceled")


# ---------------------------------------------------------------------------
# create_checkout_session view
# ---------------------------------------------------------------------------


@override_settings(
    STRIPE_SECRET_KEY="sk_test_dummy",
    SITE_URL="http://testserver",
    CHECKOUT_METADATA_SOURCE="blacklock",
)
class CreateCheckoutSessionTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)
        self.product, self.one_time, self.monthly, self.yearly = (
            make_product_with_plans("CSV")
        )
        self.url = reverse("create_checkout_session")

    def _post(self, body):
        return self.client.post(
            self.url,
            data=json.dumps(body) if not isinstance(body, (bytes, str)) else body,
            content_type="application/json",
        )

    def test_get_returns_405(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 405)

    @override_settings(STRIPE_SECRET_KEY="")
    def test_missing_stripe_key_returns_503(self):
        resp = self._post({"price_plan_id": self.one_time.id})
        self.assertEqual(resp.status_code, 503)
        self.assertIn("Stripe is not configured", resp.json()["error"])

    def test_invalid_json_body_returns_400(self):
        resp = self._post(b"not-json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "Invalid JSON body.")

    def test_missing_price_plan_id_returns_400(self):
        resp = self._post({})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "Invalid price_plan_id.")

    def test_non_numeric_price_plan_id_returns_400(self):
        resp = self._post({"price_plan_id": "abc"})
        self.assertEqual(resp.status_code, 400)

    def test_unknown_price_plan_returns_404(self):
        resp = self._post({"price_plan_id": 999_999})
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.json()["error"], "Price plan not found.")

    def test_inactive_product_or_plan_returns_404(self):
        self.product.active = False
        self.product.save(update_fields=["active"])
        resp = self._post({"price_plan_id": self.one_time.id})
        self.assertEqual(resp.status_code, 404)

    def test_invalid_stripe_price_id_returns_400(self):
        other_product = Product.objects.create(name="Bad", active=True)
        bad = PricePlan.objects.create(
            product=other_product,
            plan_type=PricePlan.PlanType.ONE_TIME,
            amount_cents=100,
            stripe_price_id="not-a-price-id",
            active=True,
        )
        resp = self._post({"price_plan_id": bad.id})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Stripe Price ID", resp.json()["error"])

    @patch("stripe.checkout.Session.create")
    def test_one_time_plan_uses_payment_mode(self, mock_create):
        mock_create.return_value = MagicMock(url="https://stripe.test/redirect")
        resp = self._post({"price_plan_id": self.one_time.id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["url"], "https://stripe.test/redirect")
        kwargs = mock_create.call_args.kwargs
        self.assertEqual(kwargs["mode"], "payment")
        self.assertEqual(kwargs["line_items"][0]["price"], self.one_time.stripe_price_id)
        self.assertEqual(kwargs["metadata"]["checkout_source"], "blacklock")
        self.assertEqual(
            kwargs["metadata"]["price_plan_id"], str(self.one_time.id)
        )

    @patch("stripe.checkout.Session.create")
    def test_monthly_plan_uses_subscription_mode(self, mock_create):
        mock_create.return_value = MagicMock(url="https://stripe.test/sub")
        resp = self._post({"price_plan_id": self.monthly.id})
        self.assertEqual(resp.status_code, 200)
        kwargs = mock_create.call_args.kwargs
        self.assertEqual(kwargs["mode"], "subscription")
        self.assertEqual(
            kwargs["subscription_data"]["metadata"]["price_plan_id"],
            str(self.monthly.id),
        )

    @patch("stripe.checkout.Session.create")
    def test_stripe_error_returned_as_400(self, mock_create):
        mock_create.side_effect = stripe.error.StripeError("nope")
        resp = self._post({"price_plan_id": self.one_time.id})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("nope", resp.json()["error"])


# ---------------------------------------------------------------------------
# Webhook endpoint
# ---------------------------------------------------------------------------


@override_settings(
    STRIPE_SECRET_KEY="sk_test_dummy",
    STRIPE_WEBHOOK_SECRET="whsec_dummy",
    CHECKOUT_METADATA_SOURCE="blacklock",
)
class WebhookEndpointTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)
        self.product, self.one_time, self.monthly, self.yearly = (
            make_product_with_plans("WHK")
        )
        self.url = reverse("stripe_webhook")

    def _post(self, payload: bytes = b"{}", headers: dict | None = None):
        headers = headers or {"HTTP_STRIPE_SIGNATURE": "t=1,v1=fake"}
        return self.client.post(
            self.url, data=payload, content_type="application/json", **headers
        )

    def test_get_returns_405(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 405)

    def test_missing_signature_header_returns_400(self):
        resp = self.client.post(self.url, data=b"{}", content_type="application/json")
        self.assertEqual(resp.status_code, 400)

    @override_settings(STRIPE_WEBHOOK_SECRET="")
    def test_missing_webhook_secret_returns_503(self):
        resp = self._post()
        self.assertEqual(resp.status_code, 503)

    @patch("stripe.Webhook.construct_event")
    def test_invalid_signature_returns_400(self, mock_construct):
        mock_construct.side_effect = stripe.error.SignatureVerificationError(
            "bad sig", "sig"
        )
        resp = self._post()
        self.assertEqual(resp.status_code, 400)

    @patch("stripe.Webhook.construct_event")
    def test_invalid_payload_returns_400(self, mock_construct):
        mock_construct.side_effect = ValueError("bad json")
        resp = self._post()
        self.assertEqual(resp.status_code, 400)

    @patch("stripe.checkout.Session.retrieve")
    @patch("stripe.Webhook.construct_event")
    def test_payment_session_creates_purchase(self, mock_construct, mock_retrieve):
        event = make_checkout_event(
            session_id="cs_test_pay",
            mode="payment",
            price_plan_id=self.one_time.id,
        )
        mock_construct.return_value = event
        mock_retrieve.return_value = event["data"]["object"]

        resp = self._post()
        self.assertEqual(resp.status_code, 200)

        purchase = Purchase.objects.get(stripe_checkout_session_id="cs_test_pay")
        self.assertEqual(purchase.status, Purchase.Status.PAID)
        self.assertEqual(purchase.product, self.product)
        self.assertEqual(purchase.price_plan, self.one_time)
        self.assertEqual(purchase.customer_email, "buyer@example.com")
        self.assertIsNotNone(purchase.paid_at)
        self.assertEqual(purchase.amount_total_cents, 4900)

        ev = StripeWebhookEvent.objects.get(event_id=event["id"])
        self.assertTrue(ev.handled)

    @patch("stripe.Subscription.retrieve")
    @patch("stripe.checkout.Session.retrieve")
    @patch("stripe.Webhook.construct_event")
    def test_subscription_session_creates_subscription_record(
        self, mock_construct, mock_session_retrieve, mock_sub_retrieve
    ):
        event = make_checkout_event(
            session_id="cs_test_sub",
            mode="subscription",
            price_plan_id=self.monthly.id,
            subscription_id="sub_test_42",
        )
        # The session retrieve returns the same dict as the webhook payload but
        # with `subscription` already expanded into a dict.
        expanded = dict(event["data"]["object"])
        expanded["subscription"] = make_subscription_object(
            sub_id="sub_test_42",
            price_plan_id=self.monthly.id,
        )
        mock_construct.return_value = event
        mock_session_retrieve.return_value = expanded
        mock_sub_retrieve.return_value = expanded["subscription"]

        resp = self._post()
        self.assertEqual(resp.status_code, 200)

        sub = SubscriptionRecord.objects.get(stripe_subscription_id="sub_test_42")
        self.assertEqual(sub.product, self.product)
        self.assertEqual(sub.price_plan, self.monthly)
        self.assertEqual(sub.status, "active")
        self.assertFalse(sub.cancel_at_period_end)
        self.assertIsNotNone(sub.current_period_end)

        self.assertFalse(Purchase.objects.exists())

    @patch("stripe.checkout.Session.retrieve")
    @patch("stripe.Webhook.construct_event")
    def test_wrong_checkout_source_is_ignored(
        self, mock_construct, mock_retrieve
    ):
        event = make_checkout_event(
            session_id="cs_other_app",
            mode="payment",
            price_plan_id=self.one_time.id,
            source="other_app",
        )
        mock_construct.return_value = event
        mock_retrieve.return_value = event["data"]["object"]

        resp = self._post()
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Purchase.objects.exists())
        self.assertTrue(StripeWebhookEvent.objects.filter(handled=True).exists())

    @patch("stripe.checkout.Session.retrieve")
    @patch("stripe.Webhook.construct_event")
    def test_idempotency_replay_creates_no_duplicates(
        self, mock_construct, mock_retrieve
    ):
        event = make_checkout_event(
            session_id="cs_test_replay",
            mode="payment",
            price_plan_id=self.one_time.id,
            event_id="evt_replay_1",
        )
        mock_construct.return_value = event
        mock_retrieve.return_value = event["data"]["object"]

        first = self._post()
        second = self._post()
        third = self._post()

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(third.status_code, 200)
        self.assertEqual(
            Purchase.objects.filter(stripe_checkout_session_id="cs_test_replay").count(),
            1,
        )
        self.assertEqual(
            StripeWebhookEvent.objects.filter(event_id="evt_replay_1").count(), 1
        )

    @patch("stripe.Webhook.construct_event")
    def test_subscription_updated_refreshes_record(self, mock_construct):
        SubscriptionRecord.objects.create(
            stripe_subscription_id="sub_upd",
            product=self.product,
            price_plan=self.monthly,
            status="active",
        )
        sub = make_subscription_object(
            sub_id="sub_upd",
            status="past_due",
            current_period_end=1_950_000_000,
            cancel_at_period_end=True,
        )
        mock_construct.return_value = {
            "id": "evt_upd",
            "type": "customer.subscription.updated",
            "data": {"object": sub},
        }

        resp = self._post()
        self.assertEqual(resp.status_code, 200)
        rec = SubscriptionRecord.objects.get(stripe_subscription_id="sub_upd")
        self.assertEqual(rec.status, "past_due")
        self.assertTrue(rec.cancel_at_period_end)

    @patch("stripe.Webhook.construct_event")
    def test_subscription_deleted_marks_canceled(self, mock_construct):
        SubscriptionRecord.objects.create(
            stripe_subscription_id="sub_del",
            product=self.product,
            price_plan=self.monthly,
            status="active",
            cancel_at_period_end=True,
        )
        mock_construct.return_value = {
            "id": "evt_del",
            "type": "customer.subscription.deleted",
            "data": {"object": {"id": "sub_del"}},
        }
        resp = self._post()
        self.assertEqual(resp.status_code, 200)
        rec = SubscriptionRecord.objects.get(stripe_subscription_id="sub_del")
        self.assertEqual(rec.status, "canceled")
        self.assertFalse(rec.cancel_at_period_end)

    @patch("stripe.Webhook.construct_event")
    def test_invoice_payment_failed_marks_past_due(self, mock_construct):
        SubscriptionRecord.objects.create(
            stripe_subscription_id="sub_fail",
            product=self.product,
            price_plan=self.monthly,
            status="active",
        )
        mock_construct.return_value = {
            "id": "evt_fail",
            "type": "invoice.payment_failed",
            "data": {"object": {"subscription": "sub_fail"}},
        }
        resp = self._post()
        self.assertEqual(resp.status_code, 200)
        rec = SubscriptionRecord.objects.get(stripe_subscription_id="sub_fail")
        self.assertEqual(rec.status, "past_due")


# ---------------------------------------------------------------------------
# Seed management command
# ---------------------------------------------------------------------------


class SeedCommandTests(TestCase):
    def test_seed_warns_without_env_vars(self):
        out = StringIO()
        call_command("seed_blacklock_demo", stdout=out)
        self.assertIn("Set all of these env vars", out.getvalue())
        self.assertEqual(Product.objects.count(), 0)

    def test_seed_creates_products_with_env_vars(self):
        env = {
            "SEED_PRICE_STARTER_ONETIME": "price_s_one",
            "SEED_PRICE_STARTER_MONTHLY": "price_s_mo",
            "SEED_PRICE_STARTER_YEARLY": "price_s_yr",
            "SEED_PRICE_PRO_ONETIME": "price_p_one",
            "SEED_PRICE_PRO_MONTHLY": "price_p_mo",
            "SEED_PRICE_PRO_YEARLY": "price_p_yr",
        }
        with patch.dict("os.environ", env, clear=False):
            out = StringIO()
            call_command("seed_blacklock_demo", stdout=out)

        self.assertEqual(Product.objects.count(), 2)
        starter = Product.objects.get(name="Blacklock Starter")
        self.assertEqual(starter.price_plans.count(), 3)
        self.assertEqual(
            starter.price_plans.get(plan_type=PricePlan.PlanType.MONTHLY).stripe_price_id,
            "price_s_mo",
        )

    def test_seed_is_idempotent(self):
        env = {
            "SEED_PRICE_STARTER_ONETIME": "price_s_one",
            "SEED_PRICE_STARTER_MONTHLY": "price_s_mo",
            "SEED_PRICE_STARTER_YEARLY": "price_s_yr",
            "SEED_PRICE_PRO_ONETIME": "price_p_one",
            "SEED_PRICE_PRO_MONTHLY": "price_p_mo",
            "SEED_PRICE_PRO_YEARLY": "price_p_yr",
        }
        with patch.dict("os.environ", env, clear=False):
            call_command("seed_blacklock_demo", stdout=StringIO())
            call_command("seed_blacklock_demo", stdout=StringIO())
            call_command("seed_blacklock_demo", "--force", stdout=StringIO())

        self.assertEqual(Product.objects.count(), 2)
        self.assertEqual(PricePlan.objects.count(), 6)
