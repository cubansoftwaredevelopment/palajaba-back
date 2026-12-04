"""Comprueba el contrato HTTP final tras retirar el flujo antiguo /me/sync."""

from __future__ import annotations

import unittest

from app.main import app


class RetiredAccountSyncRoutesE2ETests(unittest.TestCase):
    def test_all_legacy_account_sync_routes_are_absent_from_the_api(self) -> None:
        # OpenAPI refleja el árbol final de rutas de producción, sin iniciar Mongo.
        api_paths = app.openapi()["paths"]
        retired_routes = (
            ("POST", "/api/auth/me/sync"),
            ("PUT", "/api/auth/me/sync/perfil"),
            ("POST", "/api/customers/me/sync"),
            ("PUT", "/api/customers/me/sync/pedidos"),
            ("POST", "/api/gestores/me/sync"),
            ("PUT", "/api/gestores/me/sync/productos"),
            ("POST", "/api/mensajeros/me/sync"),
            ("PUT", "/api/mensajeros/me/sync/rutas"),
            ("POST", "/api/admin/me/sync"),
            ("PUT", "/api/admin/me/sync/ajustes"),
        )

        for method, path in retired_routes:
            with self.subTest(method=method, path=path):
                # El método y la ruta ya no deben figurar en el contrato HTTP publicado.
                self.assertNotIn(method.lower(), api_paths.get(path, {}))

    def test_authenticated_profile_routes_remain_in_the_api(self) -> None:
        # El retiro se limita al flujo antiguo y conserva las lecturas normales de perfil.
        api_paths = app.openapi()["paths"]
        for path in (
            "/api/auth/me",
            "/api/customers/me",
            "/api/gestores/me",
            "/api/mensajeros/me",
        ):
            with self.subTest(path=path):
                self.assertIn("get", api_paths.get(path, {}))


if __name__ == "__main__":
    unittest.main()
