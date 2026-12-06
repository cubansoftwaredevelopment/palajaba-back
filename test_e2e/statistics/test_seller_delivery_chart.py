from __future__ import annotations

import unittest
from datetime import datetime, timezone

from bson import ObjectId

from app.seller_statistics.delivery_analytics import completed_delivery_chart_for_seller


SELLER_ID = str(ObjectId("65a000000000000000000001"))
OTHER_SELLER_ID = str(ObjectId("65a000000000000000000002"))
ORDER_ID = ObjectId("65b000000000000000000001")


def order(**overrides):
    return {
        "_id": ORDER_ID,
        "seller_id": SELLER_ID,
        "status": "completed",
        "delivery_requested": True,
        "completed_at": datetime(2026, 11, 4, 14, 30, tzinfo=timezone.utc),
        "payment_method": "contact",
        "delivery_price": 100,
        "delivery_currency": "CUP",
        **overrides,
    }


def assignment(**overrides):
    return {
        "seller_id": ObjectId(SELLER_ID),
        "order_id": ORDER_ID,
        "status": "closed",
        "fee_amount": 30,
        "fee_currency": "CUP",
        **overrides,
    }


class SellerDeliveryChartTests(unittest.TestCase):
    def test_only_completed_deliveries_closed_for_this_seller_are_counted(self):
        result = completed_delivery_chart_for_seller(
            [
                order(),
                order(_id=ObjectId(), status="pending_confirmation", delivery_price=999),
                order(_id=ObjectId(), delivery_requested=False, delivery_price=999),
                order(_id=ObjectId(), delivery_price=999),
            ],
            [
                assignment(),
                assignment(order_id=ObjectId(), seller_id=ObjectId(OTHER_SELLER_ID)),
                assignment(order_id=ObjectId(), status="assigned"),
            ],
            seller_id=SELLER_ID,
            start="2026-11-04",
            end="2026-11-04",
        )

        self.assertEqual(result["mixed_currency_orders"], 0)
        self.assertEqual(result["series"][0]["points"][0]["store_gain"], 100.0)
        self.assertEqual(result["series"][0]["points"][0]["courier_expense"], 30.0)
        self.assertEqual(result["series"][0]["points"][0]["total"], 130.0)

    def test_total_sums_store_gain_and_courier_expense(self):
        result = completed_delivery_chart_for_seller(
            [order(delivery_price=2000)],
            [assignment(fee_amount=1000)],
            seller_id=SELLER_ID,
            start="2026-11-04",
            end="2026-11-04",
        )
        point = result["series"][0]["points"][0]

        self.assertEqual(point["store_gain"], 2000.0)
        self.assertEqual(point["courier_expense"], 1000.0)
        self.assertEqual(point["total"], 3000.0)

    def test_mixed_currency_keeps_expense_separate_and_omits_total(self):
        result = completed_delivery_chart_for_seller(
            [order()],
            [assignment(fee_amount=5, fee_currency="USD")],
            seller_id=SELLER_ID,
            start="2026-11-04",
            end="2026-11-04",
        )
        series = {item["currency"]: item["points"][0] for item in result["series"]}

        self.assertEqual(result["mixed_currency_orders"], 1)
        self.assertEqual(series["CUP"]["store_gain"], 100.0)
        self.assertIsNone(series["CUP"]["total"])
        self.assertEqual(series["USD"]["courier_expense"], 5.0)
        self.assertIsNone(series["USD"]["total"])

    def test_qvapay_keeps_its_current_net_store_gain_calculation(self):
        result = completed_delivery_chart_for_seller(
            [order(payment_method="qvapay", delivery_price=500)],
            [assignment(fee_amount=120)],
            seller_id=SELLER_ID,
            start="2026-11-04",
            end="2026-11-04",
        )
        point = result["series"][0]["points"][0]

        self.assertEqual(point["store_gain"], 380.0)
        self.assertEqual(point["courier_expense"], 120.0)
        self.assertEqual(point["total"], 500.0)


if __name__ == "__main__":
    unittest.main()
