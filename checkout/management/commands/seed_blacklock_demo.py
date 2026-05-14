"""
Create sample Blacklock products and price plans.

Stripe Price IDs must match your Dashboard (test mode). You can pass flags,
set environment variables, or edit records in admin after seeding.

Environment variables (optional):
  SEED_PRICE_STARTER_ONETIME, SEED_PRICE_STARTER_MONTHLY, SEED_PRICE_STARTER_YEARLY
  SEED_PRICE_PRO_ONETIME, SEED_PRICE_PRO_MONTHLY, SEED_PRICE_PRO_YEARLY
"""

import os

from django.db import transaction
from django.core.management.base import BaseCommand

from checkout.models import PricePlan, Product


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


class Command(BaseCommand):
    help = "Seed demo products (Blacklock Starter + Pro) with three plans each."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Create/update even if products with the same names already exist.",
        )

    def handle(self, *args, **options):
        force = options["force"]

        starter = (
            _env("SEED_PRICE_STARTER_ONETIME"),
            _env("SEED_PRICE_STARTER_MONTHLY"),
            _env("SEED_PRICE_STARTER_YEARLY"),
        )
        pro = (
            _env("SEED_PRICE_PRO_ONETIME"),
            _env("SEED_PRICE_PRO_MONTHLY"),
            _env("SEED_PRICE_PRO_YEARLY"),
        )

        if not all(starter) or not all(pro):
            self.stdout.write(
                self.style.WARNING(
                    "Set all of these env vars (or export them in your shell), then re-run:\n"
                    "  SEED_PRICE_STARTER_ONETIME, SEED_PRICE_STARTER_MONTHLY, SEED_PRICE_STARTER_YEARLY\n"
                    "  SEED_PRICE_PRO_ONETIME, SEED_PRICE_PRO_MONTHLY, SEED_PRICE_PRO_YEARLY\n"
                    "Each value must be a Stripe Price id (price_...).\n"
                    "Alternatively, create products manually in /admin/.\n"
                )
            )
            return

        with transaction.atomic():
            self._upsert_product(
                name="Blacklock Starter",
                description=(
                    "Entry tier for demos and interviews. Includes one-time and subscription options."
                ),
                plans=(
                    (PricePlan.PlanType.ONE_TIME, starter[0], 4900),
                    (PricePlan.PlanType.MONTHLY, starter[1], 1200),
                    (PricePlan.PlanType.YEARLY, starter[2], 9900),
                ),
                force=force,
            )
            self._upsert_product(
                name="Blacklock Pro",
                description="Pro tier for subscription flows, webhooks, and renewal testing.",
                plans=(
                    (PricePlan.PlanType.ONE_TIME, pro[0], 9900),
                    (PricePlan.PlanType.MONTHLY, pro[1], 2500),
                    (PricePlan.PlanType.YEARLY, pro[2], 19900),
                ),
                force=force,
            )

        self.stdout.write(self.style.SUCCESS("Demo products and price plans are ready."))

    def _upsert_product(self, name, description, plans, force):
        product = Product.objects.filter(name=name).first()
        if product and not force:
            self.stdout.write(f'Skip existing product "{name}" (use --force to refresh plans).')
            return

        if not product:
            product = Product.objects.create(
                name=name,
                description=description,
                active=True,
            )
            self.stdout.write(self.style.NOTICE(f"Created product: {name}"))
        else:
            product.description = description
            product.active = True
            product.save(update_fields=["description", "active", "updated_at"])
            self.stdout.write(self.style.NOTICE(f"Updated product: {name}"))

        for plan_type, stripe_price_id, cents in plans:
            PricePlan.objects.update_or_create(
                product=product,
                plan_type=plan_type,
                defaults={
                    "currency": "nzd",
                    "amount_cents": cents,
                    "stripe_price_id": stripe_price_id,
                    "active": True,
                },
            )
            self.stdout.write(f"  Plan {plan_type}: {stripe_price_id}")
