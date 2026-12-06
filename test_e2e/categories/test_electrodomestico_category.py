from __future__ import annotations

import unittest

from app.categories.service import (
    DEFAULT_CATEGORIES,
    business_category_name,
    business_category_source_ids,
    normalize_business_category_id,
    parse_product_global_category_id,
)
from app.catalogs.catalog_theme import map_local_category_name_to_business_category


class ElectrodomesticoCategoryTests(unittest.TestCase):
    def test_category_is_available_as_a_global_product_category(self):
        category = next((item for item in DEFAULT_CATEGORIES if item["id"] == "electrodomestico"), None)

        self.assertEqual(category, {"id": "electrodomestico", "name": "Electrodoméstico"})
        self.assertEqual(parse_product_global_category_id("electrodomestico"), "electrodomestico")
        self.assertEqual(business_category_name("electrodomestico"), "Electrodoméstico")

    def test_plural_legacy_ids_and_local_names_resolve_to_the_new_category(self):
        for alias in ("electrodomesticos", "electrodomésticos", "electrodoméstico"):
            self.assertEqual(normalize_business_category_id(alias), "electrodomestico")
            self.assertEqual(parse_product_global_category_id(alias), "electrodomestico")

        self.assertEqual(map_local_category_name_to_business_category("Electrodomésticos"), "electrodomestico")
        self.assertIn("electrodomesticos", business_category_source_ids("electrodomestico"))


if __name__ == "__main__":
    unittest.main()
