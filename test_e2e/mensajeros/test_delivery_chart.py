from __future__ import annotations

import unittest
from datetime import datetime, timezone

from app.mensajeros.analytics import completed_delivery_chart


def order(**overrides):
    return {
        "assignment_status": "closed",
        "status": "completed",
        "completed_at": datetime(2026, 11, 4, 14, 30, tzinfo=timezone.utc),
        "payment_method": "contact",
        "delivery_price": 100,
        "delivery_currency": "CUP",
        "fee_amount": 30,
        "fee_currency": "CUP",
        **overrides,
    }


class MessengerDeliveryChartTests(unittest.TestCase):
    def test_groups_daily_store_gain_expense_and_total_for_completed_orders(self):
        result = completed_delivery_chart([
            order(),
            order(delivery_price=50, fee_amount=10),
            order(status="pending_confirmation", delivery_price=999),
            order(assignment_status="cancelled", delivery_price=999),
            order(completed_at=datetime(2026, 11, 3, 14, 30, tzinfo=timezone.utc), delivery_price=999),
        ])

        self.assertEqual(result["mixed_currency_orders"], 0)
        self.assertEqual(len(result["series"]), 1)
        self.assertEqual(result["series"][0]["currency"], "CUP")
        self.assertEqual(result["series"][0]["points"], [
            {
                "date": "2026-11-03",
                "label": "2026-11-03",
                "store_gain": 999.0,
                "courier_expense": 30.0,
                "total": 1029.0,
            },
            {
                "date": "2026-11-04",
                "label": "2026-11-04",
                "store_gain": 150.0,
                "courier_expense": 40.0,
                "total": 190.0,
            },
        ])

    def test_mixed_currencies_keep_expense_separate_and_skip_total(self):
        result = completed_delivery_chart([order(delivery_price=200, fee_amount=5, fee_currency="USD")])
        series = {item["currency"]: item["points"][0] for item in result["series"]}

        self.assertEqual(result["mixed_currency_orders"], 1)
        self.assertEqual(series["CUP"]["store_gain"], 200.0)
        self.assertIsNone(series["CUP"]["total"])
        self.assertEqual(series["USD"]["courier_expense"], 5.0)
        self.assertIsNone(series["USD"]["total"])

    def test_qvapay_keeps_gross_delivery_and_net_store_gain_when_currency_matches(self):
        result = completed_delivery_chart([order(payment_method="qvapay", delivery_price=500, fee_amount=120)])
        point = result["series"][0]["points"][0]

        self.assertEqual(point["store_gain"], 380.0)
        self.assertEqual(point["courier_expense"], 120.0)
        self.assertEqual(point["total"], 500.0)

    def test_date_filter_uses_order_completion_date(self):
        result = completed_delivery_chart(
            [order(completed_at="2026-11-04T14:30:00Z")],
            start="2026-11-04T00:00:00",
            end="2026-11-04T23:59:59",
        )
        self.assertEqual(result["series"][0]["points"][0]["date"], "2026-11-04")


if __name__ == "__main__":
    unittest.main()
