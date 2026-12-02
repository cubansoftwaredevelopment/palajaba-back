"""E2E: al eliminar un mensajero, los pedidos que no cerró se pueden reasignar."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from test_e2e.mensajeros.utils.fixtures import (
    cleanup_seller,
    exercise_delete,
    fake_image,
    prepare_seller,
    roles_for,
    seed_orders,
    stored_case,
)
from test_e2e.utils.api import api_client
from test_e2e.utils.database import mongo_configured

CASES = (
    ("closed", "contact"),
    ("closed", "qvapay"),
    ("open", "contact"),
    ("open", "qvapay"),
    ("mixed", "contact"),
    ("mixed", "qvapay"),
)


def _echo_username():
    async def echo(username: str) -> str:
        return username.strip().lstrip("@").lower()

    return echo


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class DeleteMensajeroE2ETests(unittest.TestCase):
    def test_unclosed_orders_can_be_reassigned_after_delete(self) -> None:
        for situation, payment in CASES:
            with self.subTest(situation=situation, payment=payment):
                self._run(situation, payment)

    def _run(self, situation: str, payment: str) -> None:
        seller = prepare_seller()
        seller_id = seller["seller_id"]
        roles = roles_for(situation)
        order_ids = seed_orders(seller, qvapay=payment == "qvapay", count=len(roles))
        pushes: list[dict] = []

        async def capture(tokens, title, body, data=None):
            pushes.append({"title": title, "data": data or {}, "tokens": list(tokens)})

        try:
            with api_client() as client, \
                 patch("app.mensajeros.service.notify_device_tokens", new=capture), \
                 patch("app.mensajeros.service.notify_seller_notice", new_callable=AsyncMock), \
                 patch("app.mensajeros.service.publish_seller_data_update", new_callable=AsyncMock), \
                 patch("app.payments.service._notify_customer", new_callable=AsyncMock), \
                 patch("app.mensajeros.service.verify_qvapay_username", new_callable=AsyncMock, side_effect=_echo_username()), \
                 patch("app.mensajeros.routes.store_image", new_callable=AsyncMock, return_value=fake_image()):
                result = exercise_delete(
                    client,
                    seller=seller,
                    order_ids=order_ids,
                    roles=roles,
                    payment=payment,
                )
            self.assertEqual(result.get("step"), "done", result)
            result["pushes"] = pushes
            self._assert_case(result, situation, payment)
        finally:
            cleanup_seller(seller_id)

    def _assert_case(self, result: dict, situation: str, payment: str) -> None:
        self.assertEqual(result["revoked_status"], 401)
        removed = [item for item in result["pushes"] if item["data"].get("screen") == "mensajero_removed"]
        self.assertTrue(removed, result["pushes"])
        self.assertTrue(removed[0]["tokens"])

        before = {item["id"]: item for item in result["before_batches"]}
        batch = before[result["batch_id"]]
        if situation == "closed":
            self.assertEqual(batch["status"], "completed")
        else:
            self.assertEqual(batch["status"], "in_progress")

        for order_id, role in result["roles"].items():
            released = result["released"][order_id]
            if role == "closed":
                self.assertEqual(released["status"], "completed")
                self.assertEqual(released["mensajeria"]["status"], "closed")
                self.assertEqual(result["after"][order_id]["status"], "completed")
                self.assertEqual(result["after"][order_id]["mensajeria"]["status"], "closed")
                continue
            self.assertEqual(released["status"], "pending_confirmation")
            self.assertIsNone(released["mensajeria"])
            if payment == "qvapay":
                self.assertEqual(released["payment_method"], "qvapay")
                self.assertEqual(released["qvapay"]["payment_status"], "paid")
            else:
                self.assertNotEqual(released["payment_method"], "qvapay")
            self.assertEqual(result["reassigned_status"], 200, result["reassigned_body"])
            again = result["after"][order_id]
            self.assertEqual(again["status"], "pending_confirmation")
            self.assertEqual(again["mensajeria"]["status"], "assigned")
            self.assertEqual(again["mensajeria"]["pay_via"], result["pay_via"])

        stored = stored_case(result["messenger_id"], result["batch_id"])
        self.assertIsNone(stored["messenger"])
        self.assertEqual(stored["devices"], 0)
        if situation == "open":
            self.assertEqual(stored["batch_status"], "cancelled")
        else:
            self.assertEqual(stored["batch_status"], "completed")
        closed_ids = {order_id for order_id, role in result["roles"].items() if role == "closed"}
        for assignment in stored["assignments"]:
            if assignment["order_id"] in closed_ids:
                self.assertEqual(assignment["status"], "closed")
            else:
                self.assertEqual(assignment["status"], "cancelled")
