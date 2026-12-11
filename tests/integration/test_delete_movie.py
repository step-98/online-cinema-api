from sqlalchemy import update

from src.models.orders import OrderModel, OrderStatusEnum


async def test_a_movie_in_a_pending_order_cannot_be_deleted(client, pending_order, catalog, moderator, user):
    r = await client.delete(f"/movies/{catalog['Heat']}/", headers=moderator.headers)

    assert r.status_code == 409
    assert "existing order" in r.json()["detail"]
    order = (await client.get("/orders/", headers=user.headers)).json()[0]
    assert [item["name"] for item in order["items"]] == ["Heat", "Ronin"]  # the order is intact
    assert (await client.get(f"/movies/{catalog['Heat']}/")).status_code == 200


async def test_a_movie_in_a_canceled_order_cannot_be_deleted_either(client, pending_order, catalog, moderator, user):
    await client.post(f"/orders/{pending_order['id']}/cancel/", headers=user.headers)

    r = await client.delete(f"/movies/{catalog['Heat']}/", headers=moderator.headers)

    assert r.status_code == 409 and "existing order" in r.json()["detail"]


async def test_a_purchased_movie_keeps_its_own_message(client, pending_order, catalog, moderator, session_factory):
    async with session_factory() as session:
        await session.execute(
            update(OrderModel).where(OrderModel.id == pending_order["id"]).values(status=OrderStatusEnum.PAID)
        )
        await session.commit()

    r = await client.delete(f"/movies/{catalog['Heat']}/", headers=moderator.headers)

    assert r.status_code == 409 and "purchased" in r.json()["detail"]


async def test_a_movie_in_no_order_is_deleted_and_leaves_the_carts(client, pending_order, catalog, moderator, user):
    await client.post(f"/cart/movies/{catalog['Casino']}/", headers=user.headers)

    r = await client.delete(f"/movies/{catalog['Casino']}/", headers=moderator.headers)

    assert r.status_code == 200 and "1 user cart" in r.json()["message"]
    assert (await client.get(f"/movies/{catalog['Casino']}/")).status_code == 404
