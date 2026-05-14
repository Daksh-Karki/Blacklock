import stripe
from django.conf import settings

from ..models import PricePlan


def create_stripe_checkout_session(price_plan: PricePlan) -> stripe.checkout.Session:
    if not settings.STRIPE_SECRET_KEY:
        raise ValueError("STRIPE_SECRET_KEY is not configured.")

    stripe.api_key = settings.STRIPE_SECRET_KEY

    base = settings.SITE_URL.rstrip("/")
    meta = {
        "price_plan_id": str(price_plan.id),
        "product_id": str(price_plan.product_id),
        "checkout_source": settings.CHECKOUT_METADATA_SOURCE,
    }
    if price_plan.plan_type in (
        PricePlan.PlanType.MONTHLY,
        PricePlan.PlanType.YEARLY,
    ):
        mode = "subscription"
        return stripe.checkout.Session.create(
            mode=mode,
            line_items=[{"price": price_plan.stripe_price_id, "quantity": 1}],
            success_url=f"{base}/checkout/success/?session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{base}/checkout/cancel/",
            metadata=meta,
            subscription_data={"metadata": meta},
        )

    return stripe.checkout.Session.create(
        mode="payment",
        line_items=[{"price": price_plan.stripe_price_id, "quantity": 1}],
        success_url=f"{base}/checkout/success/?session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=f"{base}/checkout/cancel/",
        metadata=meta,
    )
