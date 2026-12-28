"""Checkout QvaPay de publicidad, webhook, libro y OTP +53."""

from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, patch

from app.advertising.service import invoice_amounts
from app.config import settings
from app.notifications.otp_manager import can_send_sms, send_custom_sms, send_otp, send_sms_campaign, verify_otp
from app.notifications.otp_manager.nox_provider import OtpSendResult
from test_e2e.advertising.utils.fixtures import (
    SECRET,
    cleanup_db,
    fake_invoice,
    purchase_ledger,
    seed_admin_contact_db,
    seed_seller,
    sign_webhook,
)
from test_e2e.products.utils.fixtures import cleanup_db as cleanup_product_sellers
from test_e2e.products.utils.fixtures import headers_for
from test_e2e.utils.api import api_client
from test_e2e.utils.database import mongo_configured


class OtpManagerTests(unittest.IsolatedAsyncioTestCase):
    def test_can_send_sms_only_plus_53(self) -> None:
        self.assertTrue(can_send_sms("+5351234567"))
        self.assertTrue(can_send_sms("51234567"))
        self.assertFalse(can_send_sms("+12125551234"))
        self.assertFalse(can_send_sms(""))

    async def test_send_otp_email_uses_smtp_and_skips_sms_outside_cuba(self) -> None:
        with (
            patch.object(settings, "app_env", "production"),
            patch(
                "app.notifications.otp_manager.otp_manager.nox_provider.send_otp",
                new_callable=AsyncMock,
            ) as nox_send,
            patch(
                "app.notifications.otp_manager.otp_manager.send_email_otp",
                new_callable=AsyncMock,
            ) as smtp_send,
        ):
            smtp_send.return_value = OtpSendResult(hash="pljemail.1.abc")
            result = await send_otp(email="tienda@test.com", phone_e164="+12125551234")
            self.assertEqual(result.hash, "pljemail.1.abc")
            smtp_send.assert_awaited_once_with("tienda@test.com")
            nox_send.assert_not_awaited()

    async def test_development_skips_email_otp_without_nox(self) -> None:
        with (
            patch.object(settings, "app_env", "development"),
            patch(
                "app.notifications.otp_manager.otp_manager.nox_provider.send_otp",
                new_callable=AsyncMock,
            ) as nox_send,
            patch(
                "app.notifications.otp_manager.otp_manager.send_email_otp",
                new_callable=AsyncMock,
            ) as smtp_send,
        ):
            result = await send_otp(email="tienda@test.com", phone_e164="+5351234567")
            self.assertEqual(result.hash, "development-otp-bypass")
            nox_send.assert_not_awaited()
            smtp_send.assert_not_awaited()

    async def test_development_still_skips_sms_otp(self) -> None:
        with (
            patch.object(settings, "app_env", "development"),
            patch(
                "app.notifications.otp_manager.otp_manager.nox_provider.send_otp",
                new_callable=AsyncMock,
            ) as nox_send,
        ):
            result = await send_otp(phone_e164="+5351234567")
            self.assertEqual(result.hash, "development-otp-bypass")
            nox_send.assert_not_awaited()

    async def test_development_skips_custom_sms_and_campaigns(self) -> None:
        with (
            patch.object(settings, "app_env", "development"),
            patch(
                "app.notifications.otp_manager.otp_manager.nox_provider.send_custom_sms",
                new_callable=AsyncMock,
            ) as nox_sms,
            patch(
                "app.notifications.otp_manager.otp_manager.nox_provider.send_sms_campaign",
                new_callable=AsyncMock,
            ) as nox_campaign,
        ):
            sms = await send_custom_sms(phone_e164="+5351234567", message="Aviso")
            campaign = await send_sms_campaign(name="Aviso", message="Aviso", recipients=["+5351234567"])
            self.assertTrue(sms["skipped"])
            self.assertEqual(sms["reason"], "development")
            self.assertTrue(campaign["skipped"])
            self.assertEqual(campaign["reason"], "development")
            nox_sms.assert_not_awaited()
            nox_campaign.assert_not_awaited()

    async def test_email_otp_verifies_locally_without_nox(self) -> None:
        delivered: dict[str, str] = {}

        def capture_delivery(recipient: str, subject: str, text: str, html_body: str) -> None:
            delivered["text"] = text
            delivered["html"] = html_body
            delivered["subject"] = subject
            delivered["recipient"] = recipient

        with (
            patch.object(settings, "app_env", "production"),
            patch.object(settings, "otp_smtp_host", "smtp.example.com"),
            patch.object(settings, "otp_smtp_from", "support@palajaba.com"),
            patch("app.notifications.otp_manager.email_otp.secrets.randbelow", return_value=123456),
            patch("app.notifications.otp_manager.email_otp._deliver", capture_delivery),
            patch(
                "app.notifications.otp_manager.otp_manager.nox_provider.verify_otp",
                new_callable=AsyncMock,
            ) as nox_verify,
        ):
            result = await send_otp(email="tienda@test.com")
            code = delivered["text"].split(" es ", 1)[1].split(".", 1)[0]
            self.assertIn("cid:palajaba-logo@palajaba.com", delivered["html"])
            self.assertIn(code, delivered["html"])
            self.assertIn("Pa' La Jaba", delivered["subject"])
            await verify_otp(otp_hash=result.hash, code=code)
            nox_verify.assert_not_awaited()
            with self.assertRaises(Exception) as caught:
                await verify_otp(otp_hash=result.hash, code="000000")
            self.assertEqual(caught.exception.status_code, 400)
            nox_verify.assert_not_awaited()

    async def test_send_otp_phone_only_rejects_non_cuba(self) -> None:
        with (
            patch.object(settings, "app_env", "production"),
            patch(
                "app.notifications.otp_manager.otp_manager.nox_provider.send_otp",
                new_callable=AsyncMock,
            ) as mocked,
        ):
            with self.assertRaises(Exception) as caught:
                await send_otp(phone_e164="+12125551234")
            mocked.assert_not_awaited()
            self.assertEqual(caught.exception.status_code, 400)


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class AdvertisingE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cleanup_product_sellers()
        cleanup_db()

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_db()
        cleanup_product_sellers()

    def test_invoice_includes_exchange_fee(self) -> None:
        plan, fee, total = invoice_amounts(15)
        self.assertEqual(plan, 15.0)
        self.assertEqual(fee, 0.0)
        self.assertEqual(total, 15.0)

    def test_checkout_webhook_ledger_and_idempotent_sms(self) -> None:
        seller = seed_seller()
        seed_admin_contact_db()
        sms = AsyncMock(return_value={"success": True})

        with (
            patch.object(settings, "qvapay_app_id", "app-e2e"),
            patch.object(settings, "qvapay_app_secret", SECRET),
            patch("app.advertising.service.create_invoice", side_effect=fake_invoice),
            patch("app.advertising.service.send_custom_sms", sms),
            api_client() as client,
        ):
            public = client.get("/api/platform/advertising-plans")
            self.assertEqual(public.status_code, 200, public.text)
            ads10 = next(item for item in public.json()["plans"] if item["id"] == "ads-10")
            self.assertEqual(ads10["exchange_fee_usd"], 0.0)
            self.assertEqual(ads10["invoice_amount_usd"], ads10["amount_usd"])

            started = client.post(
                "/api/advertising/checkout",
                headers=headers_for(seller),
                json={"plan_id": "ads-10"},
            )
            self.assertEqual(started.status_code, 200, started.text)
            body = started.json()
            self.assertEqual(body["invoice_amount_usd"], ads10["amount_usd"])
            self.assertEqual(body["exchange_fee_usd"], 0.0)
            expected_invoice = body["invoice_amount_usd"]
            self.assertTrue(body["payment_url"].startswith("https://qvapay.com/pay/"))
            self.assertIn("Plan 1 10 días", fake_invoice.last_description)
            self.assertEqual(
                fake_invoice.last_products,
                [
                    {
                        "name": "Publicidad Plan 1 10 días",
                        "price": ads10["amount_usd"],
                    },
                ],
            )
            purchase_id = body["purchase_id"]

            payload = {
                "status": "paid",
                "remote_id": purchase_id,
                "transaction_uuid": f"tx-{purchase_id}",
            }
            raw = json.dumps(payload).encode("utf-8")
            bad = client.post(
                "/api/payments/qvapay/webhook",
                content=raw,
                headers={"content-type": "application/json", "x-qvapay-signature": "sha256=dead"},
            )
            self.assertEqual(bad.status_code, 401, bad.text)

            paid = client.post(
                "/api/payments/qvapay/webhook",
                content=raw,
                headers={"content-type": "application/json", "x-qvapay-signature": sign_webhook(raw)},
            )
            self.assertEqual(paid.status_code, 200, paid.text)

            again = client.post(
                "/api/payments/qvapay/webhook",
                content=raw,
                headers={"content-type": "application/json", "x-qvapay-signature": sign_webhook(raw)},
            )
            self.assertEqual(again.status_code, 200, again.text)

        self.assertEqual(sms.await_count, 2)
        phones = {call.kwargs["phone_e164"] for call in sms.await_args_list}
        self.assertEqual(phones, {"+5355511122", "+5355511133"})

        docs = purchase_ledger(purchase_id)
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["kind"], "income")
        self.assertEqual(docs[0]["currency"], "USD")
        self.assertEqual(float(docs[0]["amount"]), expected_invoice)
