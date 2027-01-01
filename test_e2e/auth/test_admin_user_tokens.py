"""El panel marca el token del usuario y puede borrar el de un pendiente."""

from __future__ import annotations

import unittest
from datetime import timedelta

from bson import ObjectId

from app.database import (
    get_customer_devices_collection,
    get_customer_otp_challenges_collection,
    get_customers_collection,
    get_pending_confirmations_collection,
    get_registration_otp_challenges_collection,
    get_registrations_collection,
    get_seller_devices_collection,
)
from app.utils.datetime import to_utc_naive, utc_now
from test_e2e.auth.utils.fixtures import store_name, unique_email, unique_phone
from test_e2e.utils.api import admin_auth_headers, api_client
from test_e2e.utils.database import mongo_configured, run_db

MARKER = "admin_user_tokens_e2e_v1"


async def cleanup() -> None:
    await get_registrations_collection().delete_many({MARKER: True})
    await get_customers_collection().delete_many({MARKER: True})
    await get_seller_devices_collection().delete_many({MARKER: True})
    await get_customer_devices_collection().delete_many({MARKER: True})
    await get_pending_confirmations_collection().delete_many({MARKER: True})
    await get_registration_otp_challenges_collection().delete_many({MARKER: True})
    await get_customer_otp_challenges_collection().delete_many({MARKER: True})


async def seed() -> dict[str, str]:
    await cleanup()
    now = to_utc_naive(utc_now())
    seller_with_token = ObjectId()
    seller_without_token = ObjectId()
    customer_with_token = ObjectId()
    customer_without_token = ObjectId()
    pending_id = ObjectId()
    pending_email = f"pendiente.{pending_id}@auth-e2e.test"
    pending_phone = unique_phone(pending_id)

    await get_registrations_collection().insert_many([
        {
            "_id": seller_with_token,
            "status": "approved",
            "store_name": store_name(str(seller_with_token)),
            "store_slug": f"token-e2e-{seller_with_token}",
            "transfer_id": f"TOKEN-{seller_with_token}",
            "phone": unique_phone(seller_with_token),
            "email": unique_email(str(seller_with_token)),
            "billing_period": "monthly",
            "created_at": now,
            MARKER: True,
        },
        {
            "_id": seller_without_token,
            "status": "approved",
            "store_name": store_name(str(seller_without_token)),
            "store_slug": f"token-e2e-{seller_without_token}",
            "transfer_id": f"TOKEN-{seller_without_token}",
            "phone": unique_phone(seller_without_token),
            "email": unique_email(str(seller_without_token)),
            "billing_period": "monthly",
            "created_at": now,
            MARKER: True,
        },
    ])
    await get_seller_devices_collection().insert_one({
        "seller_id": seller_with_token,
        "token": f"seller-token-{seller_with_token}",
        "platform": "android",
        "updated_at": now,
        MARKER: True,
    })
    await get_customers_collection().insert_many([
        {
            "_id": customer_with_token,
            "full_name": "Cliente Con Token",
            "email": f"cliente.{customer_with_token}@auth-e2e.test",
            "phone": unique_phone(customer_with_token),
            "identity_card": f"CI{str(customer_with_token)[-10:]}",
            "created_at": now,
            MARKER: True,
        },
        {
            "_id": customer_without_token,
            "full_name": "Cliente Sin Token",
            "email": f"cliente.{customer_without_token}@auth-e2e.test",
            "phone": unique_phone(customer_without_token),
            "identity_card": f"CI{str(customer_without_token)[-10:]}",
            "created_at": now,
            MARKER: True,
        },
    ])
    await get_customer_devices_collection().insert_one({
        "customer_id": customer_with_token,
        "token": f"customer-token-{customer_with_token}",
        "platform": "android",
        "updated_at": now,
        MARKER: True,
    })
    await get_pending_confirmations_collection().insert_one({
        "_id": pending_id,
        "kind": "seller",
        "email": pending_email,
        "phone": pending_phone,
        "store_name": store_name(str(pending_id)),
        "display_name": store_name(str(pending_id)),
        "email_verified": False,
        "phone_verified": False,
        "created_at": now,
        "updated_at": now,
        MARKER: True,
    })
    await get_registration_otp_challenges_collection().insert_one({
        "kind": "trial",
        "email": pending_email,
        "phone": pending_phone,
        "store_name": store_name(str(pending_id)),
        "email_hash": "token-e2e-email-hash",
        "phone_hash": "token-e2e-phone-hash",
        "email_verified": False,
        "phone_verified": False,
        "expires_at": now + timedelta(hours=1),
        "created_at": now,
        MARKER: True,
    })
    return {
        "seller_with_token": str(seller_with_token),
        "seller_without_token": str(seller_without_token),
        "customer_with_token": str(customer_with_token),
        "customer_without_token": str(customer_without_token),
        "pending_id": str(pending_id),
        "pending_email": pending_email,
    }


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class AdminUserTokenE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ids = run_db(seed)

    @classmethod
    def tearDownClass(cls) -> None:
        run_db(cleanup)

    def test_admin_lists_token_status_and_deletes_pending_token(self) -> None:
        headers = admin_auth_headers()
        with api_client() as client:
            sellers = client.get("/api/admin/registrations?status=all", headers=headers)
            self.assertEqual(sellers.status_code, 200, sellers.text)
            seller_rows = {item["id"]: item for item in sellers.json()}
            self.assertTrue(seller_rows[self.ids["seller_with_token"]]["has_valid_token"])
            self.assertFalse(seller_rows[self.ids["seller_without_token"]]["has_valid_token"])

            customers = client.get("/api/admin/customers", headers=headers)
            self.assertEqual(customers.status_code, 200, customers.text)
            customer_rows = {item["id"]: item for item in customers.json()}
            self.assertTrue(customer_rows[self.ids["customer_with_token"]]["has_valid_token"])
            self.assertFalse(customer_rows[self.ids["customer_without_token"]]["has_valid_token"])

            pending = client.get("/api/admin/pending-confirmations", headers=headers)
            self.assertEqual(pending.status_code, 200, pending.text)
            pending_row = next(item for item in pending.json() if item["email"] == self.ids["pending_email"])
            self.assertTrue(pending_row["has_valid_token"])

            deleted = client.delete(
                f"/api/admin/pending-confirmations/{pending_row['id']}/token",
                headers=headers,
            )
            self.assertEqual(deleted.status_code, 200, deleted.text)
            self.assertFalse(deleted.json()["has_valid_token"])

            pending_after = client.get("/api/admin/pending-confirmations", headers=headers)
            self.assertEqual(pending_after.status_code, 200, pending_after.text)
            pending_row_after = next(
                item for item in pending_after.json() if item["email"] == self.ids["pending_email"]
            )
            self.assertFalse(pending_row_after["has_valid_token"])

        remaining = run_db(
            lambda: get_registration_otp_challenges_collection().count_documents(
                {"email": self.ids["pending_email"]}
            )
        )
        self.assertEqual(remaining, 0)
