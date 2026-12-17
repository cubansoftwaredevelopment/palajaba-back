"""La tienda cancela un pedido en ruta y el mensajero recibe el aviso."""

from __future__ import annotations

import unittest

from bson import ObjectId

from app.database import (
    get_mensajeria_asignaciones_collection,
    get_mensajeria_batches_collection,
    get_mensajero_notifications_collection,
    get_orders_collection,
)
from test_e2e.payments.utils.customer_cancel import (
    cleanup_case,
    patched_client,
    seed_customer,
    seed_messenger,
    seed_order,
    seed_route,
)
from test_e2e.products.utils.fixtures import seed_seller
from test_e2e.utils.api import seller_auth_headers
from test_e2e.utils.database import mongo_configured, run_db


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class StoreCancelNoticeE2ETests(unittest.TestCase):
    def test_started_route_notifies_the_messenger(self) -> None:
        seller = seed_seller(plan_tier="basic")
        self.addCleanup(lambda: run_db(lambda: cleanup_case(seller["seller_id"])))
        customer_id = run_db(lambda: seed_customer())
        order_id = run_db(lambda: seed_order(seller, customer_id, payment="contact"))
        messenger_id = run_db(lambda: seed_messenger(seller["seller_id"]))
        run_db(lambda: seed_route(seller["seller_id"], order_id, started=True, messenger_id=messenger_id))
        run_db(lambda: get_orders_collection().update_one(
            {"_id": ObjectId(order_id)},
            {"$set": {"status": "in_transit"}},
        ))
        headers = seller_auth_headers(seller_id=seller["seller_id"], store_name=seller["store_name"])

        with patched_client() as (client, _transfer, push, _sms):
            cancelled = client.delete(f"/api/auth/me/orders/{order_id}", headers=headers)
            self.assertEqual(cancelled.status_code, 204, cancelled.text)
            stored = run_db(lambda: get_orders_collection().find_one({"_id": ObjectId(order_id)}))
            self.assertEqual(stored["status"], "cancelled")
            assignment = run_db(lambda: get_mensajeria_asignaciones_collection().find_one({"order_id": ObjectId(order_id)}))
            self.assertEqual(assignment["status"], "cancelled")
            batch = run_db(lambda: get_mensajeria_batches_collection().find_one({"_id": assignment["batch_id"]}))
            self.assertEqual(batch["status"], "cancelled")
            notice = run_db(lambda: get_mensajero_notifications_collection().find_one({"mensajero_id": ObjectId(messenger_id)}))
            self.assertEqual(notice["title"], "Pedido cancelado")
            self.assertEqual(notice["kind"], "store_cancel")
            self.assertIn(order_id[-6:].upper(), notice["content"])
            self.assertIn("tienda", notice["content"].lower())
            push.assert_awaited()
            self.assertEqual(push.await_args.args[1], "Pedido cancelado")
            self.assertIn(order_id[-6:].upper(), push.await_args.args[2])
