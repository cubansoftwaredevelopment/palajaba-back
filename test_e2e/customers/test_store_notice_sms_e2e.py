"""E2E: compra de SMS para avisos (QvaPay) y envío con créditos."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bson import ObjectId

from app.config import settings
from app.database import get_registrations_collection
from app.payments.qvapay import QvaPayInvoice
from test_e2e.customers.utils.fixtures import cleanup_db, seed_notice_seller
from test_e2e.payments.utils.fixtures import SECRET, sign_webhook
from test_e2e.utils.api import api_client, seller_auth_headers
from test_e2e.utils.database import mongo_configured, run_db

SMS_UNIT_USD = 0.07
PLATFORM_SETTINGS = SimpleNamespace(
    notice_sms_unit_price_usd=SMS_UNIT_USD,
    qvapay_plan_discount_percent=0,
)


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class StoreNoticeSmsE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cleanup_db()

    def tearDown(self) -> None:
        cleanup_db()

    def test_qvapay_purchase_webhook_adds_sms_credits(self) -> None:
        seller = run_db(seed_notice_seller)
        headers = seller_auth_headers(seller_id=seller["seller_id"], store_name=seller["store_name"])
        invoice = QvaPayInvoice(
            "https://qvapay.com/pay/sms-e2e",
            "sms-tx-e2e",
            0.35,
            "",
            {},
        )
        quantity = 5

        with patch.multiple(settings, qvapay_app_secret=SECRET, qvapay_app_id="app-sms-e2e"), \
             patch("app.customer_accounts.store_sms_service.qvapay_configured", return_value=True), \
             patch("app.customer_accounts.store_sms_service.get_platform_settings", new_callable=AsyncMock, return_value=PLATFORM_SETTINGS), \
             patch("app.customer_accounts.store_sms_service.create_invoice", new_callable=AsyncMock, return_value=invoice) as create_invoice, \
             api_client() as client:
            balance = client.get("/api/customers/store/notice-sms", headers=headers)
            self.assertEqual(balance.status_code, 200, balance.text)
            self.assertEqual(balance.json()["sms_credits"], 0)
            self.assertEqual(balance.json()["unit_price_usd"], SMS_UNIT_USD)

            created = client.post(
                "/api/customers/store/notice-sms/purchases",
                headers=headers,
                json={"quantity": quantity},
            )
            self.assertEqual(created.status_code, 200, created.text)
            checkout = created.json()
            self.assertEqual(checkout["quantity"], quantity)
            self.assertEqual(checkout["status"], "pending")
            self.assertAlmostEqual(checkout["invoice_amount_usd"], SMS_UNIT_USD * quantity)
            create_invoice.assert_awaited_once()
            self.assertAlmostEqual(create_invoice.await_args.kwargs["amount"], SMS_UNIT_USD * quantity)

            invoice.remote_id = f"store-sms-{checkout['purchase_id']}"
            webhook = json.dumps({
                "remote_id": invoice.remote_id,
                "transaction_uuid": invoice.transaction_uuid,
                "status": "paid",
            }).encode()
            webhook_headers = {
                "x-qvapay-signature": sign_webhook(webhook),
                "content-type": "application/json",
            }
            paid = client.post("/api/payments/qvapay/webhook", content=webhook, headers=webhook_headers)
            self.assertEqual(paid.status_code, 200, paid.text)

            purchase = client.get(
                f"/api/customers/store/notice-sms/purchases/{checkout['purchase_id']}",
                headers=headers,
            )
            self.assertEqual(purchase.status_code, 200, purchase.text)
            self.assertEqual(purchase.json()["status"], "paid")

            balance_after = client.get("/api/customers/store/notice-sms", headers=headers)
            self.assertEqual(balance_after.json()["sms_credits"], quantity)

    def test_purchase_rejects_quantity_over_100(self) -> None:
        seller = run_db(seed_notice_seller)
        headers = seller_auth_headers(seller_id=seller["seller_id"], store_name=seller["store_name"])
        with patch("app.customer_accounts.store_sms_service.qvapay_configured", return_value=True), \
             patch("app.customer_accounts.store_sms_service.get_platform_settings", new_callable=AsyncMock, return_value=PLATFORM_SETTINGS), \
             api_client() as client:
            response = client.post(
                "/api/customers/store/notice-sms/purchases",
                headers=headers,
                json={"quantity": 101},
            )
            self.assertEqual(response.status_code, 422)

    def test_send_notice_with_sms_uses_credits_and_calls_provider(self) -> None:
        seller = run_db(lambda: seed_notice_seller(sms_credits=2))
        headers = seller_auth_headers(seller_id=seller["seller_id"], store_name=seller["store_name"])

        with patch("app.customer_accounts.services.send_custom_sms", new_callable=AsyncMock) as send_sms, \
             api_client() as client:
            response = client.post(
                "/api/customers/store/notices",
                headers=headers,
                json={
                    "title": "Llegó stock",
                    "content": "Pasa por la tienda.",
                    "all_customers": True,
                    "send_sms": True,
                },
            )
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(body["sent_count"], 1)
            self.assertEqual(body["sms_sent"], 1)
            self.assertEqual(body["sms_credits_remaining"], 1)
            send_sms.assert_awaited_once()
            self.assertIn("Llegó stock", send_sms.await_args.kwargs["message"])

            async def fetch_seller() -> dict | None:
                return await get_registrations_collection().find_one(
                    {"_id": ObjectId(seller["seller_id"])}
                )

            doc = run_db(fetch_seller)
            self.assertIsNotNone(doc)
            self.assertEqual(doc.get("customer_notice_sms_credits"), 1)

    def test_send_sms_without_credits_returns_402(self) -> None:
        seller = run_db(seed_notice_seller)
        headers = seller_auth_headers(seller_id=seller["seller_id"], store_name=seller["store_name"])
        with api_client() as client:
            response = client.post(
                "/api/customers/store/notices",
                headers=headers,
                json={
                    "title": "Hola",
                    "content": "Mensaje corto.",
                    "all_customers": True,
                    "send_sms": True,
                },
            )
            self.assertEqual(response.status_code, 402, response.text)