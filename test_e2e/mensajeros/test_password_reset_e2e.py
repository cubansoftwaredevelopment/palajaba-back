"""E2E: el mensajero recupera la contraseña con un código SMS."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from test_e2e.auth.utils.fixtures import PHONE_CODE, fake_send_otp, fake_verify_otp
from test_e2e.mensajeros.utils.fixtures import cleanup_seller, phone_for, prepare_seller
from test_e2e.utils.api import api_client, seller_auth_headers
from test_e2e.utils.database import mongo_configured


def patch_messenger_otp():
    return patch.multiple(
        "app.mensajeros.password_reset",
        send_otp=fake_send_otp,
        verify_otp=fake_verify_otp,
    )


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class MensajeroPasswordResetE2ETests(unittest.TestCase):
    def test_sms_reset_then_login_with_new_password(self) -> None:
        seller = prepare_seller()
        alias = f"r{seller['seller_id'][-6:]}"
        phone = phone_for(seller["seller_id"], 3)
        seller_headers = seller_auth_headers(seller_id=seller["seller_id"], store_name=seller["store_name"])

        try:
            with patch_messenger_otp(), api_client() as client:
                created = client.post(
                    "/api/auth/me/mensajeros",
                    headers=seller_headers,
                    json={
                        "first_name": "Luis",
                        "last_name": "Mensajero",
                        "phone": phone,
                        "username": alias,
                    },
                )
                self.assertEqual(created.status_code, 200, created.text)

                login = client.post("/api/mensajeros/login", json={"username": alias})
                self.assertEqual(login.status_code, 200, login.text)
                setup = client.post("/api/mensajeros/setup", json={
                    "setup_token": login.json()["requires_setup"]["setup_token"],
                    "password": "clave-e2e",
                })
                self.assertEqual(setup.status_code, 200, setup.text)

                started = client.post("/api/mensajeros/password-reset/start", json={"username": alias})
                self.assertEqual(started.status_code, 200, started.text)
                challenge_id = started.json()["challenge_id"]
                self.assertIn("****", started.json()["phone_hint"])

                resent = client.post(
                    "/api/mensajeros/password-reset/otp/resend",
                    json={"challenge_id": challenge_id},
                )
                self.assertEqual(resent.status_code, 200, resent.text)

                confirmed = client.post(
                    "/api/mensajeros/password-reset/otp/confirm",
                    json={"challenge_id": challenge_id, "code": PHONE_CODE},
                )
                self.assertEqual(confirmed.status_code, 200, confirmed.text)

                completed = client.post(
                    "/api/mensajeros/password-reset/complete",
                    json={"challenge_id": challenge_id, "password": "cambiada9"},
                )
                self.assertEqual(completed.status_code, 200, completed.text)

                old_login = client.post(
                    "/api/mensajeros/login",
                    json={"username": alias, "password": "clave-e2e"},
                )
                new_login = client.post(
                    "/api/mensajeros/login",
                    json={"username": alias, "password": "cambiada9"},
                )

            self.assertEqual(old_login.status_code, 401, old_login.text)
            self.assertEqual(new_login.status_code, 200, new_login.text)
            self.assertTrue(new_login.json().get("access_token"))
        finally:
            cleanup_seller(seller["seller_id"])
