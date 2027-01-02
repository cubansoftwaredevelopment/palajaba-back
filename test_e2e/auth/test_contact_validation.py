"""Correo permanente y teléfono cubano."""

from __future__ import annotations

import unittest

from bson import ObjectId
from pydantic import ValidationError

from app.admin.pending_confirmations import INVALID_CONTACT_STATUS, pending_public
from app.auth.schemas import RegisterRequest
from app.database import get_orders_collection, get_pending_confirmations_collection
from app.orders.schemas import DeliveryInfo, DeliveryInfoPublic
from app.utils.datetime import to_utc_naive, utc_now
from app.utils.email import INVALID_EMAIL_MESSAGE, is_disposable_email, normalize_permanent_email
from app.utils.phone import normalize_phone_digits
from test_e2e.auth.utils.fixtures import seed_seller, store_name, unique_email, unique_phone
from test_e2e.utils.api import admin_auth_headers, api_client, seller_auth_headers
from test_e2e.utils.database import mongo_configured, run_db


class ContactValidationTests(unittest.TestCase):
    def test_permanent_email_and_cuban_phone(self) -> None:
        self.assertFalse(is_disposable_email("persona@gmail.com"))
        self.assertEqual(normalize_permanent_email("Persona@Gmail.com"), "persona@gmail.com")
        self.assertEqual(normalize_permanent_email("tienda.recon@gmail.com"), "tienda.recon@gmail.com")
        self.assertEqual(normalize_phone_digits("51234567"), "51234567")
        self.assertEqual(normalize_phone_digits("+5351234567"), "51234567")

    def test_disposable_email_and_invalid_phone_are_rejected(self) -> None:
        for email in (
            "persona@mailinator.com",
            "persona@mail.yopmail.com",
            "persona@example.com",
            "XSS1798771722640@gmail.com",
            "reconxss1798771667945@gmail.com",
            "recon.xss.1798771626569@gmail.com",
            "recon_xss_1798771626569@gmail.com",
            "recon.xss2.1798771547463@gmail.com",
            "x1798770638978@gmail.com",
        ):
            with self.assertRaises(ValueError) as caught:
                normalize_permanent_email(email)
            self.assertEqual(str(caught.exception), INVALID_EMAIL_MESSAGE)
        with self.assertRaises(ValueError):
            normalize_phone_digits("12345678")

    def test_register_schema_rejects_disposable_email(self) -> None:
        with self.assertRaises(ValidationError) as caught:
            RegisterRequest(
                kind="trial",
                store_name="Tienda prueba",
                email="persona@yopmail.com",
                phone="51234567",
                password="nueva123",
                accepted_terms=True,
            )
        self.assertIn(INVALID_EMAIL_MESSAGE, str(caught.exception))

    def test_delivery_phone_must_be_cuban(self) -> None:
        with self.assertRaises(ValidationError):
            DeliveryInfo(recipient_name="Ana", address="Calle 1", phone_primary="12345678")
        delivery = DeliveryInfo(recipient_name="Ana", address="Calle 1", phone_primary="51234567")
        self.assertEqual(delivery.phone_primary, "51234567")

    def test_stored_delivery_phone_can_be_listed(self) -> None:
        delivery = DeliveryInfoPublic(
            recipient_name="Ana",
            address="Calle 1",
            phone_primary="05543595",
        )
        self.assertEqual(delivery.phone_primary, "05543595")

    def test_invalid_pending_contact_has_its_own_status(self) -> None:
        public = pending_public({
            "_id": ObjectId(),
            "kind": "customer",
            "full_name": "Prueba",
            "email": "persona@mailinator.com",
            "phone": "12345678",
        })
        self.assertEqual(public.status_label, INVALID_CONTACT_STATUS)


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class ContactValidationE2ETests(unittest.TestCase):
    def test_disposable_register_is_saved_as_invalidated(self) -> None:
        seller_id = ObjectId()
        email = f"tienda.{seller_id}@mailinator.com"
        payload = {
            "kind": "trial",
            "store_name": store_name(str(seller_id)),
            "email": email,
            "phone": unique_phone(seller_id),
            "password": "nueva123",
            "accepted_terms": True,
        }
        try:
            with api_client() as client:
                started = client.post("/api/register/otp/start", json=payload)
                self.assertEqual(started.status_code, 422, started.text)
                self.assertIn(INVALID_EMAIL_MESSAGE, started.text)
                listed = client.get("/api/admin/pending-confirmations", headers=admin_auth_headers())
                self.assertEqual(listed.status_code, 200, listed.text)
                match = next((item for item in listed.json() if item["email"] == email), None)
                self.assertIsNotNone(match)
                self.assertEqual(match["status_label"], INVALID_CONTACT_STATUS)
        finally:
            run_db(lambda: get_pending_confirmations_collection().delete_many({"email": email}))

    def test_disposable_customer_register_is_saved_as_invalidated(self) -> None:
        customer_id = ObjectId()
        email = f"cliente.{customer_id}@yopmail.com"
        payload = {
            "full_name": "Cliente Prueba",
            "email": email,
            "phone": unique_phone(customer_id),
            "identity_card": f"CI{str(customer_id)[-10:]}",
            "password": "nueva123",
            "accepted_terms": True,
        }
        try:
            with api_client() as client:
                started = client.post("/api/customers/register/otp/start", json=payload)
                self.assertEqual(started.status_code, 422, started.text)
                self.assertIn(INVALID_EMAIL_MESSAGE, started.text)
                listed = client.get("/api/admin/pending-confirmations", headers=admin_auth_headers())
                self.assertEqual(listed.status_code, 200, listed.text)
                match = next((item for item in listed.json() if item["email"] == email), None)
                self.assertIsNotNone(match)
                self.assertEqual(match["status_label"], INVALID_CONTACT_STATUS)
        finally:
            run_db(lambda: get_pending_confirmations_collection().delete_many({"email": email}))

    def test_stored_invalid_phone_lists_as_invalidated(self) -> None:
        seller_id = ObjectId()
        email = unique_email(str(seller_id))

        async def seed() -> None:
            await get_pending_confirmations_collection().insert_one({
                "kind": "seller",
                "email": email,
                "phone": "12345678",
                "store_name": store_name(str(seller_id)),
                "email_verified": False,
                "phone_verified": False,
            })

        try:
            run_db(seed)
            with api_client() as client:
                listed = client.get("/api/admin/pending-confirmations", headers=admin_auth_headers())
            self.assertEqual(listed.status_code, 200, listed.text)
            match = next((item for item in listed.json() if item["email"] == email), None)
            self.assertIsNotNone(match)
            self.assertEqual(match["status_label"], INVALID_CONTACT_STATUS)
        finally:
            run_db(lambda: get_pending_confirmations_collection().delete_many({"email": email}))

    def test_seller_orders_list_with_legacy_delivery_phone(self) -> None:
        seller = seed_seller()
        order_id = ObjectId()
        now = to_utc_naive(utc_now())

        async def seed_order() -> None:
            await get_orders_collection().insert_one({
                "_id": order_id,
                "seller_id": seller["seller_id"],
                "store_name": seller["store_name"],
                "status": "completed",
                "items": [{
                    "product_id": str(ObjectId()),
                    "name": "Arroz",
                    "quantity": 1,
                    "unit_price": 10,
                    "currency": "CUP",
                }],
                "subtotals": [{"currency": "CUP", "amount": 10}],
                "delivery_requested": True,
                "delivery": {
                    "recipient_name": "Ana",
                    "address": "Calle 1",
                    "phone_primary": "05543595",
                    "phone_secondary": None,
                    "notes": None,
                },
                "created_at": now,
                "updated_at": now,
                "completed_at": now,
            })

        try:
            run_db(seed_order)
            with api_client() as client:
                listed = client.get(
                    "/api/auth/me/orders",
                    headers=seller_auth_headers(
                        seller_id=seller["seller_id"],
                        store_name=seller["store_name"],
                    ),
                )
            self.assertEqual(listed.status_code, 200, listed.text)
            match = next((item for item in listed.json()["items"] if item["id"] == str(order_id)), None)
            self.assertIsNotNone(match)
            self.assertEqual(match["delivery"]["phone_primary"], "05543595")
        finally:
            run_db(lambda: get_orders_collection().delete_one({"_id": order_id}))
