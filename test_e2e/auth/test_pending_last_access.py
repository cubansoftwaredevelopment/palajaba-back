"""El último acceso de un pendiente sale de la presencia del dispositivo."""

from __future__ import annotations

import unittest
from datetime import timedelta

from bson import ObjectId

from app.database import (
    get_app_devices_collection,
    get_pending_confirmations_collection,
    get_registration_otp_challenges_collection,
)
from app.utils.datetime import to_utc_naive, utc_now
from test_e2e.auth.utils.fixtures import store_name, unique_phone
from test_e2e.utils.api import admin_auth_headers, api_client
from test_e2e.utils.database import mongo_configured, run_db

MARKER = "pending_last_access_e2e_v1"


async def cleanup() -> None:
    await get_pending_confirmations_collection().delete_many({MARKER: True})
    await get_registration_otp_challenges_collection().delete_many({MARKER: True})
    await get_app_devices_collection().delete_many({MARKER: True})


async def seed() -> dict[str, str]:
    await cleanup()
    now = to_utc_naive(utc_now())
    pending_id = ObjectId()
    device_id = f"pending-access-{pending_id}"
    email = f"pendiente.{pending_id}@auth-e2e.test"
    phone = unique_phone(pending_id)
    last_seen = now - timedelta(hours=5)
    await get_pending_confirmations_collection().insert_one({
        "_id": pending_id,
        "kind": "seller",
        "email": email,
        "phone": phone,
        "store_name": store_name(str(pending_id)),
        "display_name": store_name(str(pending_id)),
        "device_id": device_id,
        "email_verified": False,
        "phone_verified": False,
        "created_at": now - timedelta(days=2),
        "updated_at": now,
        MARKER: True,
    })
    await get_registration_otp_challenges_collection().insert_one({
        "kind": "trial",
        "email": email,
        "phone": phone,
        "store_name": store_name(str(pending_id)),
        "device_id": device_id,
        "email_hash": "last-access-email-hash",
        "phone_hash": "last-access-phone-hash",
        "expires_at": now + timedelta(hours=1),
        "created_at": now - timedelta(days=2),
        MARKER: True,
    })
    await get_app_devices_collection().insert_one({
        "device_id": device_id,
        "platform": "web",
        "last_seen": last_seen,
        "first_seen": last_seen,
        MARKER: True,
    })
    return {
        "email": email,
        "device_id": device_id,
        "last_seen": last_seen.isoformat(),
    }


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class PendingLastAccessE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ids = run_db(seed)

    @classmethod
    def tearDownClass(cls) -> None:
        run_db(cleanup)

    def test_pending_list_uses_device_last_seen_and_ignores_admin_refresh(self) -> None:
        headers = admin_auth_headers()
        with api_client() as client:
            first = client.get("/api/admin/pending-confirmations", headers=headers)
            self.assertEqual(first.status_code, 200, first.text)
            row = next(item for item in first.json() if item["email"] == self.ids["email"])
            self.assertIsNotNone(row["last_access_at"])
            first_access = row["last_access_at"]

            second = client.get("/api/admin/pending-confirmations", headers=headers)
            self.assertEqual(second.status_code, 200, second.text)
            row_again = next(item for item in second.json() if item["email"] == self.ids["email"])
            self.assertEqual(row_again["last_access_at"], first_access)

        stored = run_db(
            lambda: get_app_devices_collection().find_one({"device_id": self.ids["device_id"]})
        )
        self.assertIsNotNone(stored)
        self.assertTrue(str(first_access).startswith(stored["last_seen"].strftime("%Y-%m-%dT%H:%M")))
