"""E2E: el gestor recupera la contraseña con un código SMS."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from bson import ObjectId

from app.database import (
    get_gestor_password_reset_challenges_collection,
    get_gestores_collection,
    get_registrations_collection,
)
from test_e2e.auth.utils.fixtures import PHONE_CODE, fake_send_otp, fake_verify_otp
from test_e2e.products.utils.fixtures import seed_seller
from test_e2e.utils.api import api_client, seller_auth_headers
from test_e2e.utils.database import mongo_configured, run_db


def patch_gestor_otp():
    return patch.multiple(
        "app.gestores.password_reset",
        send_otp=fake_send_otp,
        verify_otp=fake_verify_otp,
    )


def phone_for(seed: str) -> str:
    base = (int(seed[-8:], 16) + 41) % 90_000_000 + 10_000_000
    return f"{base:08d}"


async def _cleanup_seller(seller_id: str) -> None:
    seller_oid = ObjectId(seller_id)
    await get_gestores_collection().delete_many({"seller_id": seller_oid})
    await get_gestor_password_reset_challenges_collection().delete_many({"seller_id": seller_id})
    await get_registrations_collection().delete_one({"_id": seller_oid})


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class GestorPasswordResetE2ETests(unittest.TestCase):
    def test_sms_reset_then_login_with_new_password(self) -> None:
        seller = seed_seller(plan_tier="premium")
        username = f"g{seller['seller_id'][-6:]}"
        phone = phone_for(seller["seller_id"])
        seller_headers = seller_auth_headers(seller_id=seller["seller_id"], store_name=seller["store_name"])

        try:
            with patch_gestor_otp(), api_client() as client:
                created = client.post(
                    "/api/auth/me/gestores",
                    headers=seller_headers,
                    json={"username": username},
                )
                self.assertEqual(created.status_code, 201, created.text)

                login = client.post("/api/gestores/login", json={
                    "store_name": seller["store_slug"],
                    "username": username,
                })
                self.assertEqual(login.status_code, 200, login.text)
                setup = client.post("/api/gestores/setup", json={
                    "setup_token": login.json()["requires_setup"]["setup_token"],
                    "password": "clave-e2e",
                    "phone": phone,
                })
                self.assertEqual(setup.status_code, 200, setup.text)

                started = client.post("/api/gestores/password-reset/start", json={
                    "store_name": seller["store_slug"],
                    "username": username,
                })
                self.assertEqual(started.status_code, 200, started.text)
                challenge_id = started.json()["challenge_id"]
                self.assertIn("****", started.json()["phone_hint"])

                resent = client.post(
                    "/api/gestores/password-reset/otp/resend",
                    json={"challenge_id": challenge_id},
                )
                self.assertEqual(resent.status_code, 200, resent.text)

                confirmed = client.post(
                    "/api/gestores/password-reset/otp/confirm",
                    json={"challenge_id": challenge_id, "code": PHONE_CODE},
                )
                self.assertEqual(confirmed.status_code, 200, confirmed.text)

                completed = client.post(
                    "/api/gestores/password-reset/complete",
                    json={"challenge_id": challenge_id, "password": "cambiada9"},
                )
                self.assertEqual(completed.status_code, 200, completed.text)

                old_login = client.post("/api/gestores/login", json={
                    "store_name": seller["store_slug"],
                    "username": username,
                    "password": "clave-e2e",
                })
                new_login = client.post("/api/gestores/login", json={
                    "store_name": seller["store_slug"],
                    "username": username,
                    "password": "cambiada9",
                })

            self.assertEqual(old_login.status_code, 401, old_login.text)
            self.assertEqual(new_login.status_code, 200, new_login.text)
            self.assertTrue(new_login.json().get("access_token"))
        finally:
            run_db(lambda: _cleanup_seller(seller["seller_id"]))
