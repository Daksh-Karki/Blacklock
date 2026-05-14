import json

import stripe
from django.conf import settings
from django.db.models import Prefetch
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from .models import PricePlan, Product
from .services import create_stripe_checkout_session


def home(request):
    products = (
        Product.objects.filter(active=True)
        .prefetch_related(
            Prefetch(
                "price_plans",
                queryset=PricePlan.objects.filter(active=True),
            )
        )
        .order_by("name")
    )
    return render(request, "home.html", {"products": products})


@require_POST
def create_checkout_session(request):
    if not settings.STRIPE_SECRET_KEY:
        return JsonResponse(
            {"error": "Stripe is not configured. Set STRIPE_SECRET_KEY in .env."},
            status=503,
        )

    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON body."}, status=400)

    raw_id = body.get("price_plan_id")
    try:
        plan_pk = int(raw_id)
    except (TypeError, ValueError):
        return JsonResponse({"error": "Invalid price_plan_id."}, status=400)

    try:
        price_plan = PricePlan.objects.select_related("product").get(
            pk=plan_pk,
            active=True,
            product__active=True,
        )
    except PricePlan.DoesNotExist:
        return JsonResponse({"error": "Price plan not found."}, status=404)

    sid = (price_plan.stripe_price_id or "").strip()
    if not sid.startswith("price_"):
        return JsonResponse(
            {
                "error": "This plan needs a real Stripe Price ID (price_…) in admin.",
            },
            status=400,
        )

    try:
        session = create_stripe_checkout_session(price_plan)
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=503)
    except stripe.error.StripeError as exc:
        msg = getattr(exc, "user_message", None) or str(exc) or "Stripe error."
        return JsonResponse({"error": msg}, status=400)

    return JsonResponse({"url": session.url})


def checkout_success(request):
    return render(request, "checkout/success.html")


def checkout_cancel(request):
    return render(request, "checkout/cancel.html")