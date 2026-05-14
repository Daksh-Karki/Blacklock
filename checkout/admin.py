from django.contrib import admin

from .models import (
    PricePlan,
    Product,
    Purchase,
    StripeWebhookEvent,
    SubscriptionRecord,
)


class PricePlanInline(admin.TabularInline):
    model = PricePlan
    extra = 0
    fields = (
        "plan_type",
        "currency",
        "amount_cents",
        "stripe_price_id",
        "active",
    )


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "active", "stripe_product_id", "updated_at")
    list_filter = ("active",)
    search_fields = ("name", "description")
    inlines = (PricePlanInline,)


@admin.register(PricePlan)
class PricePlanAdmin(admin.ModelAdmin):
    list_display = (
        "product",
        "plan_type",
        "amount_cents",
        "currency",
        "stripe_price_id",
        "active",
    )
    list_filter = ("plan_type", "active", "currency")
    search_fields = ("product__name", "stripe_price_id")
    autocomplete_fields = ("product",)


@admin.register(Purchase)
class PurchaseAdmin(admin.ModelAdmin):
    """One-time Checkout (mode=payment) rows only; subscriptions live under SubscriptionRecord."""

    list_display = (
        "stripe_checkout_session_id",
        "status",
        "product",
        "price_plan",
        "amount_total_cents",
        "currency",
        "paid_at",
        "created_at",
    )
    list_filter = ("status", "currency", "created_at")
    search_fields = (
        "stripe_checkout_session_id",
        "stripe_payment_intent_id",
        "customer_email",
    )
    readonly_fields = ("created_at", "updated_at")
    autocomplete_fields = ("product", "price_plan")


@admin.register(SubscriptionRecord)
class SubscriptionRecordAdmin(admin.ModelAdmin):
    list_display = (
        "stripe_subscription_id",
        "status",
        "product",
        "price_plan",
        "current_period_end",
        "cancel_at_period_end",
        "updated_at",
    )
    list_filter = ("status", "cancel_at_period_end", "updated_at")
    search_fields = ("stripe_subscription_id", "stripe_customer_id")
    readonly_fields = ("created_at", "updated_at")
    autocomplete_fields = ("product", "price_plan")


@admin.register(StripeWebhookEvent)
class StripeWebhookEventAdmin(admin.ModelAdmin):
    list_display = ("event_id", "event_type", "handled", "created_at")
    list_filter = ("handled", "event_type", "created_at")
    search_fields = ("event_id", "event_type", "error_message")
    readonly_fields = ("event_id", "event_type", "handled", "error_message", "created_at")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
