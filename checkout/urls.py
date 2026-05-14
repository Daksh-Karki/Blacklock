from django.urls import path

from . import views
from . import webhooks

urlpatterns = [
    path("", views.home, name="home"),
    path(
        "checkout/create-session/",
        views.create_checkout_session,
        name="create_checkout_session",
    ),
    path("checkout/success/", views.checkout_success, name="checkout_success"),
    path("checkout/cancel/", views.checkout_cancel, name="checkout_cancel"),
    path("stripe/webhook/", webhooks.stripe_webhook, name="stripe_webhook"),
]