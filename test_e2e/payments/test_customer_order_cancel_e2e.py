"""El cliente cancela su pedido si la ruta no empezó y la evidencia no se entregó."""

from __future__ import annotations

import unittest

from bson import ObjectId

from app.database import (
    get_mensajeria_asignaciones_collection,
    get_mensajero_notifications_collection,
    get_customer_notifications_collection,
    get_orders_collection,
)
from app.payments.qvapay import QvaPayTransferError
from test_e2e.payments.utils.customer_cancel import (
    MESSENGER_PHONE,
    cleanup_case,
    customer_order,
    customer_phone,
    patched_client,
    seed_customer,
    seed_messenger,
    seed_order,
    seed_route,
    seller_phone,
    sms_phones,
)
from test_e2e.products.utils.fixtures import seed_seller
from test_e2e.utils.api import customer_auth_headers
from test_e2e.utils.database import mongo_configured, run_db


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class CustomerOrderCancelE2ETests(unittest.TestCase):
    def assert_cancel_sms_goes_to_store_only(self, sms, store_phone: str, buyer_phone: str) -> None:
        phones = sms_phones(sms)
        self.assertIn(f"+53{store_phone}", phones)
        self.assertNotIn(f"+53{buyer_phone}", phones)
        self.assertNotIn(f"+53{MESSENGER_PHONE}", phones)

    def test_contact_order_cancels_before_the_route_starts(self) -> None:
        seller = seed_seller(plan_tier="basic")
        self.addCleanup(lambda: run_db(lambda: cleanup_case(seller["seller_id"])))
        customer_id = run_db(lambda: seed_customer())
        order_id = run_db(lambda: seed_order(seller, customer_id, payment="contact"))
        headers = customer_auth_headers(customer_id=customer_id)
        store_phone = run_db(lambda: seller_phone(seller["seller_id"]))
        buyer_phone = run_db(lambda: customer_phone(customer_id))

        with patched_client() as (client, transfer, push, sms):
            cancelled = client.post(f"/api/customers/me/orders/{order_id}/cancel", headers=headers)
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertEqual(cancelled.json()["cancelled"], True)
            self.assertEqual(cancelled.json()["refunded"], False)
            self.assertIsNone(cancelled.json()["refund_amount_usd"])
            transfer.assert_not_awaited()
            push.assert_not_awaited()
            self.assert_cancel_sms_goes_to_store_only(sms, store_phone, buyer_phone)
            listed = customer_order(client, headers, order_id)
            self.assertEqual(listed["status"], "cancelled")
            self.assertFalse(listed["route_started"])

    def test_paid_qvapay_refunds_the_full_charge_when_nothing_was_delivered(self) -> None:
        seller = seed_seller(plan_tier="basic")
        self.addCleanup(lambda: run_db(lambda: cleanup_case(seller["seller_id"])))
        customer_id = run_db(lambda: seed_customer())
        order_id = run_db(lambda: seed_order(seller, customer_id, payment="qvapay", paid=True))
        headers = customer_auth_headers(customer_id=customer_id)
        store_phone = run_db(lambda: seller_phone(seller["seller_id"]))
        buyer_phone = run_db(lambda: customer_phone(customer_id))

        with patched_client() as (client, transfer, push, sms):
            cancelled = client.post(f"/api/customers/me/orders/{order_id}/cancel", headers=headers)
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertTrue(cancelled.json()["refunded"])
            self.assertEqual(cancelled.json()["refund_amount_usd"], 110.0)
            self.assertEqual(transfer.await_args.kwargs["amount"], 110.0)
            self.assertEqual(transfer.await_args.kwargs["username"], "cliente2e")
            self.assertEqual(
                transfer.await_args.kwargs["idempotency_key"],
                f"store-order-{order_id}-customer-cancel",
            )
            push.assert_not_awaited()
            self.assert_cancel_sms_goes_to_store_only(sms, store_phone, buyer_phone)
            stored = run_db(lambda: get_orders_collection().find_one({"_id": ObjectId(order_id)}))
            self.assertEqual(stored["status"], "cancelled")
            self.assertEqual(stored["cancelled_by"], "customer")
            self.assertEqual(stored["qvapay"]["payment_status"], "refunded")
            self.assertEqual(stored["qvapay"]["release_status"], "refunded")
            self.assertEqual(stored["qvapay"]["invoice_amount_usd"], 0)
            self.assertEqual(stored["qvapay"]["refund_amount_usd"], 110.0)

    def test_failed_cancel_refund_notifies_the_customer(self) -> None:
        seller = seed_seller(plan_tier="basic")
        self.addCleanup(lambda: run_db(lambda: cleanup_case(seller["seller_id"])))
        customer_id = run_db(lambda: seed_customer())
        order_id = run_db(lambda: seed_order(seller, customer_id, payment="qvapay", paid=True))
        headers = customer_auth_headers(customer_id=customer_id)
        missing = QvaPayTransferError("Usuario destino no encontrado", provider_status=404, provider_code="NOT_FOUND")

        with patched_client() as (client, transfer, push, sms):
            transfer.side_effect = missing
            cancelled = client.post(f"/api/customers/me/orders/{order_id}/cancel", headers=headers)
            self.assertEqual(cancelled.status_code, 503, cancelled.text)
            push.assert_not_awaited()
            self.assertEqual(sms.await_count, 0)
        notes = run_db(lambda: get_customer_notifications_collection().find(
            {"customer_id": ObjectId(customer_id), "kind": "qvapay_refund_failed"},
        ).to_list(length=5))
        self.assertEqual(len(notes), 1)
        self.assertIn("No se ha encontrado tu cuenta QvaPay", notes[0]["content"])
        stored = run_db(lambda: get_orders_collection().find_one({"_id": ObjectId(order_id)}))
        self.assertEqual(stored["status"], "pending_confirmation")
        self.assertEqual(stored["qvapay"]["release_status"], "held")

    def test_unpaid_qvapay_cancels_without_a_transfer(self) -> None:
        seller = seed_seller(plan_tier="basic")
        self.addCleanup(lambda: run_db(lambda: cleanup_case(seller["seller_id"])))
        customer_id = run_db(lambda: seed_customer())
        order_id = run_db(lambda: seed_order(seller, customer_id, payment="qvapay", paid=False))
        headers = customer_auth_headers(customer_id=customer_id)
        store_phone = run_db(lambda: seller_phone(seller["seller_id"]))
        buyer_phone = run_db(lambda: customer_phone(customer_id))

        with patched_client() as (client, transfer, push, sms):
            cancelled = client.post(f"/api/customers/me/orders/{order_id}/cancel", headers=headers)
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertFalse(cancelled.json()["refunded"])
            transfer.assert_not_awaited()
            push.assert_not_awaited()
            self.assert_cancel_sms_goes_to_store_only(sms, store_phone, buyer_phone)
            stored = run_db(lambda: get_orders_collection().find_one({"_id": ObjectId(order_id)}))
            self.assertEqual(stored["status"], "cancelled")
            self.assertEqual(stored["qvapay"]["payment_status"], "cancelled")

    def test_delivered_evidence_removes_the_right_to_cancel(self) -> None:
        seller = seed_seller(plan_tier="basic")
        self.addCleanup(lambda: run_db(lambda: cleanup_case(seller["seller_id"])))
        customer_id = run_db(lambda: seed_customer())
        pending_id = run_db(lambda: seed_order(seller, customer_id, payment="qvapay", paid=True, evidence="pending"))
        rejected_id = run_db(lambda: seed_order(seller, customer_id, payment="qvapay", paid=True, evidence="rejected"))
        headers = customer_auth_headers(customer_id=customer_id)

        with patched_client() as (client, transfer, push, sms):
            pending = client.post(f"/api/customers/me/orders/{pending_id}/cancel", headers=headers)
            rejected = client.post(f"/api/customers/me/orders/{rejected_id}/cancel", headers=headers)
            self.assertEqual(pending.status_code, 409, pending.text)
            self.assertIn("evidencia", pending.json()["detail"].lower())
            self.assertEqual(rejected.status_code, 409, rejected.text)
            transfer.assert_not_awaited()
            push.assert_not_awaited()
            self.assertNotIn(f"+53{MESSENGER_PHONE}", sms_phones(sms))
            for order_id in (pending_id, rejected_id):
                stored = run_db(lambda order_id=order_id: get_orders_collection().find_one({"_id": ObjectId(order_id)}))
                self.assertEqual(stored["status"], "pending_confirmation")
                self.assertEqual(stored["qvapay"]["payment_status"], "paid")

    def test_started_route_blocks_cancel_and_lists_the_route_as_started(self) -> None:
        seller = seed_seller(plan_tier="basic")
        self.addCleanup(lambda: run_db(lambda: cleanup_case(seller["seller_id"])))
        customer_id = run_db(lambda: seed_customer())
        order_id = run_db(lambda: seed_order(seller, customer_id, payment="qvapay", paid=True))
        run_db(lambda: seed_route(seller["seller_id"], order_id, started=True))
        headers = customer_auth_headers(customer_id=customer_id)

        with patched_client() as (client, transfer, push, sms):
            listed = customer_order(client, headers, order_id)
            self.assertTrue(listed["route_started"])
            denied = client.post(f"/api/customers/me/orders/{order_id}/cancel", headers=headers)
            self.assertEqual(denied.status_code, 409, denied.text)
            self.assertIn("ruta", denied.json()["detail"].lower())
            transfer.assert_not_awaited()
            push.assert_not_awaited()
            self.assertNotIn(f"+53{MESSENGER_PHONE}", sms_phones(sms))
            notice = run_db(lambda: get_mensajero_notifications_collection().find_one({"order_id": order_id}))
            self.assertIsNone(notice)
            stored = run_db(lambda: get_orders_collection().find_one({"_id": ObjectId(order_id)}))
            self.assertEqual(stored["status"], "in_transit")
            self.assertEqual(stored["qvapay"]["payment_status"], "paid")

    def test_assignment_before_the_route_starts_can_still_be_cancelled(self) -> None:
        seller = seed_seller(plan_tier="basic")
        self.addCleanup(lambda: run_db(lambda: cleanup_case(seller["seller_id"])))
        customer_id = run_db(lambda: seed_customer())
        order_id = run_db(lambda: seed_order(seller, customer_id, payment="contact"))
        messenger_id = run_db(lambda: seed_messenger(seller["seller_id"]))
        run_db(lambda: seed_route(seller["seller_id"], order_id, started=False, messenger_id=messenger_id))
        headers = customer_auth_headers(customer_id=customer_id)
        store_phone = run_db(lambda: seller_phone(seller["seller_id"]))
        buyer_phone = run_db(lambda: customer_phone(customer_id))

        with patched_client() as (client, transfer, push, sms):
            listed = customer_order(client, headers, order_id)
            self.assertFalse(listed["route_started"])
            cancelled = client.post(f"/api/customers/me/orders/{order_id}/cancel", headers=headers)
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            transfer.assert_not_awaited()
            self.assert_cancel_sms_goes_to_store_only(sms, store_phone, buyer_phone)
            assignment = run_db(lambda: get_mensajeria_asignaciones_collection().find_one({"order_id": ObjectId(order_id)}))
            self.assertEqual(assignment["status"], "cancelled")
            notice = run_db(lambda: get_mensajero_notifications_collection().find_one({"mensajero_id": ObjectId(messenger_id)}))
            self.assertEqual(notice["title"], "Pedido cancelado")
            self.assertEqual(notice["kind"], "customer_cancel")
            self.assertIn(order_id[-6:].upper(), notice["content"])
            self.assertIsNone(notice["read_at"])
            push.assert_awaited()
            self.assertEqual(push.await_args.args[1], "Pedido cancelado")
            self.assertIn(order_id[-6:].upper(), push.await_args.args[2])

    def test_another_customer_cannot_cancel_the_order(self) -> None:
        seller = seed_seller(plan_tier="basic")
        self.addCleanup(lambda: run_db(lambda: cleanup_case(seller["seller_id"])))
        owner_id = run_db(lambda: seed_customer())
        stranger_id = run_db(lambda: seed_customer())
        order_id = run_db(lambda: seed_order(seller, owner_id, payment="contact"))

        with patched_client() as (client, transfer, push, sms):
            denied = client.post(
                f"/api/customers/me/orders/{order_id}/cancel",
                headers=customer_auth_headers(customer_id=stranger_id),
            )
            self.assertEqual(denied.status_code, 404, denied.text)
            transfer.assert_not_awaited()
            push.assert_not_awaited()
            self.assertNotIn(f"+53{MESSENGER_PHONE}", sms_phones(sms))
            stored = run_db(lambda: get_orders_collection().find_one({"_id": ObjectId(order_id)}))
            self.assertEqual(stored["status"], "pending_confirmation")
