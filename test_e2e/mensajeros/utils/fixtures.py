"""Datos y recorrido HTTP para borrar un mensajero con la ruta abierta."""

from __future__ import annotations

from types import SimpleNamespace

from bson import ObjectId

from app.database import (
    get_mensajeria_asignaciones_collection,
    get_mensajeria_batches_collection,
    get_mensajero_devices_collection,
    get_mensajeros_collection,
    get_orders_collection,
    get_registrations_collection,
)
from app.utils.datetime import to_utc_naive, utc_now
from test_e2e.products.utils.fixtures import TINY_PNG, seed_seller
from test_e2e.utils.database import run_db

MARKER = "mensajero_delete_e2e"


def phone_for(seed: str, slot: int) -> str:
    base = (int(seed[-8:], 16) + slot * 97) % 90_000_000 + 10_000_000
    return f"{base:08d}"


def roles_for(situation: str) -> list[str]:
    if situation == "closed":
        return ["closed"]
    if situation == "open":
        return ["open", "open"]
    if situation == "mixed":
        return ["closed", "open"]
    raise ValueError(situation)


async def _insert_orders(seller: dict[str, str], *, qvapay: bool, count: int) -> list[str]:
    now = to_utc_naive(utc_now())
    ids: list[str] = []
    for _ in range(count):
        order_id = ObjectId()
        document = {
            "_id": order_id,
            "seller_id": seller["seller_id"],
            "store_name": seller["store_name"],
            "status": "pending_confirmation",
            "items": [{
                "product_id": str(ObjectId()),
                "name": "Malanga",
                "quantity": 1,
                "unit_price": 400,
                "currency": "CUP",
                "line_total": 400,
            }],
            "subtotals": [{"currency": "CUP", "amount": 400}],
            "delivery_requested": True,
            "delivery": {
                "recipient_name": "Cliente E2E",
                "address": "Calle E2E 12",
                "phone_primary": "51234567",
            },
            "delivery_price": 400,
            "delivery_currency": "CUP",
            "payment_currency": "CUP",
            "origin": "manual",
            "payment_method": "qvapay" if qvapay else "contact",
            "created_at": now,
            "updated_at": now,
            "completed_at": None,
            MARKER: True,
        }
        if qvapay:
            document["qvapay"] = {
                "request_status": "accepted",
                "payment_status": "paid",
                "delivery_amount_usd": 1,
                "release_status": "held",
            }
        await get_orders_collection().insert_one(document)
        ids.append(str(order_id))
    return ids


def seed_orders(seller: dict[str, str], *, qvapay: bool, count: int) -> list[str]:
    return run_db(lambda: _insert_orders(seller, qvapay=qvapay, count=count))


def prepare_seller() -> dict[str, str]:
    return seed_seller(plan_tier="premium")


async def _cleanup(seller_id: str) -> None:
    seller_oid = ObjectId(seller_id)
    messenger_ids = [
        doc["_id"]
        async for doc in get_mensajeros_collection().find({"seller_id": seller_oid}, {"_id": 1})
    ]
    if messenger_ids:
        await get_mensajero_devices_collection().delete_many({"mensajero_id": {"$in": messenger_ids}})
    await get_mensajeria_asignaciones_collection().delete_many({"seller_id": seller_oid})
    await get_mensajeria_batches_collection().delete_many({"seller_id": seller_oid})
    await get_mensajeros_collection().delete_many({"seller_id": seller_oid})
    await get_orders_collection().delete_many({"seller_id": seller_id})
    await get_registrations_collection().delete_many({"_id": seller_oid})


def cleanup_seller(seller_id: str) -> None:
    run_db(lambda: _cleanup(seller_id))


async def _stored_case(messenger_id: str, batch_id: str) -> dict:
    messenger_oid = ObjectId(messenger_id)
    batch_oid = ObjectId(batch_id)
    messenger = await get_mensajeros_collection().find_one({"_id": messenger_oid})
    batch = await get_mensajeria_batches_collection().find_one({"_id": batch_oid})
    devices = await get_mensajero_devices_collection().count_documents({"mensajero_id": messenger_oid})
    assignments = await get_mensajeria_asignaciones_collection().find({"batch_id": batch_oid}).to_list(length=20)
    return {
        "messenger": messenger,
        "batch_status": None if batch is None else batch.get("status"),
        "devices": devices,
        "assignments": [
            {"order_id": str(item["order_id"]), "status": item.get("status")}
            for item in assignments
        ],
    }


def stored_case(messenger_id: str, batch_id: str) -> dict:
    return run_db(lambda: _stored_case(messenger_id, batch_id))


def fail(step: str, response) -> dict:
    return {"step": step, "status": response.status_code, "body": response.text}


def exercise_delete(client, *, seller: dict[str, str], order_ids: list[str], roles: list[str], payment: str) -> dict:
    from test_e2e.utils.api import seller_auth_headers

    seller_headers = seller_auth_headers(seller_id=seller["seller_id"], store_name=seller["store_name"])
    suffix = seller["seller_id"][-6:]
    qvapay = payment == "qvapay"
    pay_via = "qvapay" if qvapay else "other"
    alias = f"m{suffix}"
    created = client.post(
        "/api/auth/me/mensajeros",
        headers=seller_headers,
        json={
            "first_name": "Rocío",
            "last_name": "Mensajera",
            "phone": phone_for(seller["seller_id"], 1),
            "username": alias,
        },
    )
    if created.status_code != 200:
        return fail("create", created)
    messenger_id = created.json()["id"]

    login = client.post("/api/mensajeros/login", json={"username": alias})
    if login.status_code != 200:
        return fail("login", login)
    setup = client.post("/api/mensajeros/setup", json={
        "setup_token": login.json()["requires_setup"]["setup_token"],
        "password": "clave-e2e",
    })
    if setup.status_code != 200:
        return fail("setup", setup)
    courier_headers = {"Authorization": f"Bearer {setup.json()['access_token']}"}

    device = client.post(
        "/api/mensajeros/me/devices",
        headers=courier_headers,
        json={"token": f"device-{suffix}", "platform": "android"},
    )
    if device.status_code != 200:
        return fail("device", device)

    if qvapay:
        verified = client.put(
            "/api/mensajeros/me/qvapay",
            headers=courier_headers,
            json={"username": f"rocio{suffix}"},
        )
        if verified.status_code != 200:
            return fail("qvapay", verified)

    needs_route = "open" in roles
    vehicle_id = None
    if needs_route:
        vehicle = client.post(
            "/api/mensajeros/me/vehicles",
            headers=courier_headers,
            data={"vehicle_type": "moto", "plate": "B123456"},
            files=[("files", ("moto.png", TINY_PNG, "image/png"))],
        )
        if vehicle.status_code != 200:
            return fail("vehicle", vehicle)
        vehicle_id = vehicle.json()["vehicles"][0]["id"]

    assigned = client.post(
        "/api/auth/me/mensajeros/batches",
        headers=seller_headers,
        json={
            "client_id": f"delete-{payment}-{suffix}",
            "mensajero_id": messenger_id,
            "orders": [
                {
                    "order_id": order_id,
                    "pay_via": pay_via,
                    "fee_amount": 200,
                    "fee_currency": "CUP",
                }
                for order_id in order_ids
            ],
        },
    )
    if assigned.status_code != 200:
        return fail("assign", assigned)
    batch_id = assigned.json()["id"]

    if needs_route:
        started = client.post(
            f"/api/mensajeros/batches/{batch_id}/start",
            headers=courier_headers,
            json={"vehicle_id": vehicle_id},
        )
        if started.status_code != 200:
            return fail("start", started)

    for order_id, role in zip(order_ids, roles, strict=True):
        if role != "closed":
            continue
        evidence = client.post(
            f"/api/mensajeros/orders/{order_id}/evidence",
            headers=courier_headers,
            data={"note": "Entregado en la puerta", "client_id": f"evidence-{order_id}"},
        )
        if evidence.status_code != 200:
            return fail("evidence", evidence)

    before = client.get("/api/mensajeros/me/summary", headers=courier_headers)
    if before.status_code != 200:
        return fail("summary-before", before)

    deleted = client.delete(f"/api/auth/me/mensajeros/{messenger_id}", headers=seller_headers)
    if deleted.status_code != 200:
        return fail("delete", deleted)

    revoked = client.get("/api/mensajeros/me/summary", headers=courier_headers)
    released = client.get("/api/auth/me/orders", headers=seller_headers, params={"limit": 100})
    if released.status_code != 200:
        return fail("orders", released)

    open_ids = [order_id for order_id, role in zip(order_ids, roles, strict=True) if role == "open"]
    reassigned_status = None
    reassigned_body = ""
    if open_ids:
        replacement_alias = f"n{suffix}"
        replacement = client.post(
            "/api/auth/me/mensajeros",
            headers=seller_headers,
            json={
                "first_name": "Luis",
                "last_name": "Relevo",
                "phone": phone_for(seller["seller_id"], 2),
                "username": replacement_alias,
            },
        )
        if replacement.status_code != 200:
            return fail("replacement", replacement)
        replacement_login = client.post("/api/mensajeros/login", json={"username": replacement_alias})
        if replacement_login.status_code != 200:
            return fail("replacement-login", replacement_login)
        replacement_setup = client.post("/api/mensajeros/setup", json={
            "setup_token": replacement_login.json()["requires_setup"]["setup_token"],
            "password": "clave-e2e",
        })
        if replacement_setup.status_code != 200:
            return fail("replacement-setup", replacement_setup)
        replacement_headers = {"Authorization": f"Bearer {replacement_setup.json()['access_token']}"}
        if qvapay:
            replacement_qva = client.put(
                "/api/mensajeros/me/qvapay",
                headers=replacement_headers,
                json={"username": f"luis{suffix}"},
            )
            if replacement_qva.status_code != 200:
                return fail("replacement-qvapay", replacement_qva)
        reassigned = client.post(
            "/api/auth/me/mensajeros/batches",
            headers=seller_headers,
            json={
                "client_id": f"reassign-{payment}-{suffix}",
                "mensajero_id": replacement.json()["id"],
                "orders": [
                    {
                        "order_id": order_id,
                        "pay_via": pay_via,
                        "fee_amount": 200,
                        "fee_currency": "CUP",
                    }
                    for order_id in open_ids
                ],
            },
        )
        reassigned_status = reassigned.status_code
        reassigned_body = reassigned.text

    again = client.get("/api/auth/me/orders", headers=seller_headers, params={"limit": 100})
    if again.status_code != 200:
        return fail("orders-after", again)

    def by_id(payload: dict) -> dict[str, dict]:
        return {item["id"]: item for item in payload["items"]}

    return {
        "step": "done",
        "messenger_id": messenger_id,
        "batch_id": batch_id,
        "roles": dict(zip(order_ids, roles, strict=True)),
        "before_batches": before.json()["batches"],
        "revoked_status": revoked.status_code,
        "released": by_id(released.json()),
        "reassigned_status": reassigned_status,
        "reassigned_body": reassigned_body,
        "after": by_id(again.json()),
        "pay_via": pay_via,
    }


def fake_image():
    return SimpleNamespace(url="https://example.com/moto.png")
