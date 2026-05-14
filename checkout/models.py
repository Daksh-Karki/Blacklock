from django.db import models


class Product(models.Model):
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    active = models.BooleanField(default=True)
    stripe_product_id = models.CharField(
        max_length=255,
        blank=True,
        help_text="Optional. Stripe Product id (e.g. prod_…)",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class PricePlan(models.Model):
    class PlanType(models.TextChoices):
        ONE_TIME = "one_time", "One-time purchase"
        MONTHLY = "monthly", "Monthly subscription"
        YEARLY = "yearly", "Yearly subscription"

    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="price_plans",
    )
    plan_type = models.CharField(
        max_length=20,
        choices=PlanType.choices,
    )
    currency = models.CharField(
        max_length=3,
        default="nzd",
        help_text="Lowercase ISO currency code (Stripe)",
    )
    amount_cents = models.PositiveIntegerField(
        help_text="Amount in smallest currency unit (e.g. cents)",
    )
    stripe_price_id = models.CharField(
        max_length=255,
        help_text="Stripe Price id (e.g. price_…)",
    )
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["product", "plan_type"]
        constraints = [
            models.UniqueConstraint(
                fields=["product", "plan_type"],
                name="checkout_priceplan_unique_product_plan_type",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.product.name} — {self.get_plan_type_display()}"


class Purchase(models.Model):
    """One-time payment completed via Checkout (mode=payment)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"

    stripe_checkout_session_id = models.CharField(
        max_length=255,
        unique=True,
        db_index=True,
    )
    stripe_payment_intent_id = models.CharField(max_length=255, blank=True)
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="purchases",
    )
    price_plan = models.ForeignKey(
        PricePlan,
        on_delete=models.PROTECT,
        related_name="purchases",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    amount_total_cents = models.PositiveIntegerField(default=0)
    currency = models.CharField(max_length=3, default="nzd")
    customer_email = models.CharField(max_length=254, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Purchase {self.stripe_checkout_session_id} ({self.status})"


class SubscriptionRecord(models.Model):
    """Recurring subscription created via Checkout (mode=subscription)."""

    stripe_subscription_id = models.CharField(
        max_length=255,
        unique=True,
        db_index=True,
    )
    stripe_customer_id = models.CharField(max_length=255, blank=True)
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="subscriptions",
    )
    price_plan = models.ForeignKey(
        PricePlan,
        on_delete=models.PROTECT,
        related_name="subscriptions",
    )
    status = models.CharField(
        max_length=32,
        help_text="Stripe subscription status, e.g. active, past_due, canceled",
    )
    current_period_end = models.DateTimeField(null=True, blank=True)
    cancel_at_period_end = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self) -> str:
        return f"Subscription {self.stripe_subscription_id} ({self.status})"


class StripeWebhookEvent(models.Model):
    """Processed Stripe events for idempotency."""

    event_id = models.CharField(max_length=255, unique=True, db_index=True)
    event_type = models.CharField(max_length=120)
    handled = models.BooleanField(default=False)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.event_type} ({self.event_id})"
