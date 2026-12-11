from types import SimpleNamespace

import pytest
import stripe
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from tests.helpers import paid_event, signed_webhook


@pytest.fixture
async def paid_payment(client, pending_order, user):
    await client.post("/payments/webhook/", **signed_webhook(paid_event(pending_order["id"], 1499, "pi_key")))
    return (await client.get("/payments/", headers=user.headers)).json()[0]["id"]


def stripe_refund_succeeds(monkeypatch):
    calls = []
    monkeypatch.setattr("stripe.Refund.create", lambda **kw: calls.append(kw) or SimpleNamespace(id="re_1"))
    return calls


async def payment_status(client, user):
    return (await client.get("/payments/", headers=user.headers)).json()[0]["status"]


async def test_the_refund_carries_a_stable_idempotency_key(client, paid_payment, moderator, monkeypatch):
    calls = stripe_refund_succeeds(monkeypatch)

    r = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)

    assert r.status_code == 200
    assert calls == [{"api_key": "sk_test_dummy", "payment_intent": "pi_key", "idempotency_key": "refund-pi_key"}]


async def test_a_database_failure_after_stripe_is_finished_by_repeating(
    client, paid_payment, user, moderator, monkeypatch
):
    calls = stripe_refund_succeeds(monkeypatch)
    real_commit, state = AsyncSession.commit, {"fail": True}

    async def flaky_commit(self):
        if state["fail"]:
            state["fail"] = False
            raise SQLAlchemyError("the database went away")
        return await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", flaky_commit)

    first = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)
    assert first.status_code == 500 and "Repeat the request" in first.json()["detail"]
    assert await payment_status(client, user) == "successful"  # nothing is half-recorded

    second = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)
    assert second.status_code == 200 and second.json()["status"] == "refunded"
    assert len(calls) == 2 and calls[0]["idempotency_key"] == calls[1]["idempotency_key"]  # Stripe sees one key


async def test_a_payment_already_refunded_in_stripe_is_just_recorded(
    client, paid_payment, user, moderator, monkeypatch
):
    def already_refunded(**kwargs):
        raise stripe.InvalidRequestError(
            "Charge has already been refunded.", param=None, code="charge_already_refunded"
        )

    monkeypatch.setattr("stripe.Refund.create", already_refunded)

    r = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)

    assert r.status_code == 200 and await payment_status(client, user) == "refunded"
    assert (await client.get("/orders/", headers=user.headers)).json()[0]["status"] == "canceled"


async def test_any_other_stripe_error_leaves_the_payment_untouched(client, paid_payment, user, moderator, monkeypatch):
    def no_such_payment(**kwargs):
        raise stripe.InvalidRequestError("No such payment_intent", param="payment_intent", code="resource_missing")

    monkeypatch.setattr("stripe.Refund.create", no_such_payment)

    r = await client.post(f"/payments/{paid_payment}/refund/", headers=moderator.headers)

    assert r.status_code == 502 and await payment_status(client, user) == "successful"
