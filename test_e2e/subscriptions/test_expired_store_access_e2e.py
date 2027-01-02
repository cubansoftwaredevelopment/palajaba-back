"""Una tienda vencida sigue visible y opera pedidos, con el panel limitado."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.auth.utils import create_customer_token
from test_e2e.products.utils.fixtures import product_form
from test_e2e.subscriptions.utils.expired_fixtures import (
    cleanup_db,
    expire_seller,
    headers_for,
    photo_upload,
    seed_customer,
    seed_seller,
)
from test_e2e.utils.api import api_client
from test_e2e.utils.database import mongo_configured
from test_e2e.utils.locations import PROVINCE_ID, SELLER_MUNICIPALITY_ID


@unittest.skipUnless(mongo_configured(), "MONGODB_URL no configurada")
class ExpiredStoreAccessE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cleanup_db()

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_db()

    def test_expired_store_stays_public_and_keeps_limited_panel_access(self) -> None:
        seller = seed_seller()
        headers = headers_for(seller)
        customer_id = seed_customer()
        customer_headers = {
            "Authorization": f"Bearer {create_customer_token(customer_id=customer_id, full_name='Cliente Vencida')}"
        }

        with api_client() as client:
            category = client.post(
                "/api/auth/me/catalog/categories",
                headers=headers,
                json={"name": "Despensa"},
            )
            self.assertEqual(category.status_code, 201, category.text)
            created = client.post(
                "/api/auth/me/catalog/products",
                headers=headers,
                data=product_form(name="Arroz vencido", category_id=category.json()["id"]),
                files={"photo": photo_upload()},
            )
            self.assertEqual(created.status_code, 201, created.text)
            product = created.json()

        expire_seller(seller["seller_id"])

        with api_client() as client, patch(
            "app.orders.service.notification_service.notify_seller_new_order",
            new_callable=AsyncMock,
        ):
            store = client.get(f"/api/marketplace/stores/{seller['store_slug']}")
            self.assertEqual(store.status_code, 200, store.text)

            catalog = client.get(
                f"/api/marketplace/stores/{seller['store_slug']}/catalog",
                params={"province_id": PROVINCE_ID, "municipality_id": SELLER_MUNICIPALITY_ID},
            )
            self.assertEqual(catalog.status_code, 200, catalog.text)
            public_ids = {
                item["id"]
                for section in catalog.json().get("sections") or []
                for item in section.get("products") or []
            }
            self.assertIn(product["id"], public_ids)

            feed = client.get(
                "/api/marketplace/feed",
                params={
                    "province_id": PROVINCE_ID,
                    "municipality_id": SELLER_MUNICIPALITY_ID,
                    "global_category_id": "otros",
                },
            )
            self.assertEqual(feed.status_code, 200, feed.text)
            feed_ids = {item["id"] for item in feed.json().get("products") or []}
            self.assertIn(product["id"], feed_ids)

            order = client.post(
                "/api/marketplace/orders",
                headers=customer_headers,
                json={
                    "store_id": seller["seller_id"],
                    "items": [{
                        "product_id": product["id"],
                        "name": product["name"],
                        "quantity": 1,
                        "unit_price": product["base_price"],
                        "currency": "CUP",
                    }],
                    "payment_currency": "CUP",
                },
            )
            self.assertEqual(order.status_code, 201, order.text)
            order_id = order.json()["id"]

            updated = client.patch(
                f"/api/auth/me/orders/{order_id}",
                headers=headers,
                json={"status": "completed", "payment_currency": "CUP"},
            )
            self.assertEqual(updated.status_code, 200, updated.text)
            self.assertEqual(updated.json()["status"], "completed")

            evidence = client.post(
                f"/api/auth/me/orders/{order_id}/evidence",
                headers=headers,
                json={"content": {"type": "doc", "content": []}},
            )
            self.assertNotEqual(evidence.status_code, 403, evidence.text)

            dispute = client.post(
                f"/api/auth/me/orders/{order_id}/disputes",
                headers=headers,
                json={"text": "Consulta de la tienda vencida", "images": []},
            )
            self.assertNotEqual(dispute.status_code, 403, dispute.text)

            profile = client.patch(
                "/api/auth/me/profile",
                headers=headers,
                json={
                    "business_area": {
                        "province_id": PROVINCE_ID,
                        "province_name": "La Habana",
                        "municipality_id": SELLER_MUNICIPALITY_ID,
                        "municipality_name": "Playa",
                    },
                    "offers_delivery": False,
                    "biography": "Seguimos atendiendo pedidos.",
                    "category_ids": ["otros"],
                },
            )
            self.assertEqual(profile.status_code, 200, profile.text)
            self.assertEqual(profile.json()["biography"], "Seguimos atendiendo pedidos.")
            self.assertFalse(profile.json()["subscription_active"])

            blocked = [
                client.get("/api/auth/me/catalog", headers=headers),
                client.get("/api/customers/store/customers", headers=headers),
                client.get("/api/seller/statistics/kpis", headers=headers),
                client.get("/api/auth/me/gestores", headers=headers),
                client.get("/api/auth/me/mensajeros", headers=headers),
            ]
            for response in blocked:
                self.assertEqual(response.status_code, 403, response.text)
