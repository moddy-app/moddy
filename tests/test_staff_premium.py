"""Every Moddy staff member has Moddy Max, without it being billed."""

from types import SimpleNamespace

from utils.subscription import STAFF_TIER, get_subscription, is_subscribed


class DB:
    def __init__(self, staff=(), paid=None, broken=False):
        self.staff, self.paid, self.broken = set(staff), paid, broken

    async def get_subscription(self, user_id):
        return self.paid

    async def has_attribute(self, entity_type, entity_id, attribute):
        if self.broken:
            raise RuntimeError("down")
        return attribute == "TEAM" and entity_id in self.staff


def _bot(**kw):
    return SimpleNamespace(db=DB(**kw), redis=None)


async def test_staff_have_max_without_paying():
    sub = await get_subscription(_bot(staff={1}), 1)
    assert sub["is_active"] and sub["staff"] and sub["tier"] == STAFF_TIER
    assert await is_subscribed(_bot(staff={1}), 1)


async def test_nobody_else_gets_it():
    assert await get_subscription(_bot(staff={1}), 2) is None
    assert not await is_subscribed(_bot(staff={1}), 2)
    assert await get_subscription(_bot(staff={1}, broken=True), 1) is None


async def test_a_paid_subscription_is_kept_as_it_is():
    paid = {"tier": "yearly", "expires_at": None, "stripe_customer_id": "cus_1", "is_active": True}
    assert await get_subscription(_bot(staff={1}, paid=paid), 1) == paid
