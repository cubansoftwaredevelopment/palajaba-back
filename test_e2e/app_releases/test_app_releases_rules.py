"""Reglas de builds de app: main único, no borrar main, tope de 5."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from bson import ObjectId
from fastapi import HTTPException

from app.app_releases import rate_limit, service
from app.auth.utils import create_customer_token
from app.live.push import app_update_notification_payload
from starlette.requests import Request


class AppUpdatePushPayloadTests(unittest.TestCase):
    def test_notification_identifies_the_exact_release(self):
        payload = app_update_notification_payload(platform="Android", version="2.0.0", release_id="build-123")

        self.assertEqual(payload["data"], {
            "screen": "app_update",
            "platform": "android",
            "version": "2.0.0",
            "release_id": "build-123",
        })

    def test_notification_without_a_resolvable_release_is_skipped(self):
        self.assertIsNone(app_update_notification_payload(platform="android", version="2.0.0", release_id=""))


class AppReleaseRulesTests(unittest.IsolatedAsyncioTestCase):
    def test_normalize_version_rejects_empty(self):
        with self.assertRaises(HTTPException) as ctx:
            service._normalize_version("  ")
        self.assertEqual(ctx.exception.status_code, 400)

    def test_normalize_platform(self):
        self.assertEqual(service._normalize_platform("Android"), "android")
        with self.assertRaises(HTTPException):
            service._normalize_platform("windows")
        with self.assertRaises(HTTPException):
            service._normalize_platform("ios")

    async def test_delete_main_blocked(self):
        doc = {
            "_id": ObjectId(),
            "platform": "android",
            "version": "1.0.0",
            "is_main": True,
            "gridfs_id": ObjectId(),
        }
        with patch.object(service, "_get_release_or_404", AsyncMock(return_value=doc)):
            with self.assertRaises(HTTPException) as ctx:
                await service.delete_release(str(doc["_id"]))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("principal", ctx.exception.detail)

    async def test_get_release_metadata_resolves_the_exact_build(self):
        release_id = ObjectId()
        doc = {
            "_id": release_id,
            "platform": "android",
            "version": "2.0.0",
            "original_filename": "pala-jaba.apk",
            "size_bytes": 123,
            "is_main": False,
            "uploaded_at": None,
            "download_count": 0,
        }
        collection = MagicMock()
        collection.find_one = AsyncMock(return_value=doc)

        with patch("app.app_releases.service.get_app_releases_collection", return_value=collection):
            result = await service.get_release_metadata(str(release_id))

        self.assertEqual(result.id, str(release_id))
        self.assertEqual(result.platform, "android")
        self.assertEqual(result.version, "2.0.0")
        self.assertEqual(result.download_url, f"/api/marketplace/app-releases/{release_id}/file")

    async def test_get_release_metadata_returns_404_for_a_missing_build(self):
        collection = MagicMock()
        collection.find_one = AsyncMock(return_value=None)

        with patch("app.app_releases.service.get_app_releases_collection", return_value=collection):
            with self.assertRaises(HTTPException) as ctx:
                await service.get_release_metadata(str(ObjectId()))

        self.assertEqual(ctx.exception.status_code, 404)

    async def test_set_main_clears_previous(self):
        release_id = ObjectId()
        doc = {
            "_id": release_id,
            "platform": "android",
            "version": "2.0.0",
            "is_main": False,
            "original_filename": "app.apk",
            "size_bytes": 10,
            "uploaded_at": None,
        }
        collection = MagicMock()
        collection.update_many = AsyncMock()
        collection.update_one = AsyncMock()
        collection.find_one = AsyncMock(
            side_effect=[
                {**doc, "is_main": True},
            ]
        )
        with (
            patch.object(service, "_get_release_or_404", AsyncMock(return_value=doc)),
            patch("app.app_releases.service.get_app_releases_collection", return_value=collection),
            patch("app.live.hub.publish_app_release_update", AsyncMock()),
            patch("app.live.push.notify_app_update_devices", AsyncMock()) as notify_mock,
        ):
            result = await service.set_main_release(str(release_id))
        collection.update_many.assert_awaited()
        collection.update_one.assert_awaited()
        notify_mock.assert_awaited_once_with(platform="android", version="2.0.0", release_id=str(release_id))
        self.assertTrue(result.is_main)
        self.assertEqual(result.version, "2.0.0")

    async def test_set_main_skips_notify_when_already_main(self):
        release_id = ObjectId()
        doc = {
            "_id": release_id,
            "platform": "android",
            "version": "1.0.1",
            "is_main": True,
            "original_filename": "app.apk",
            "size_bytes": 10,
            "uploaded_at": None,
        }
        collection = MagicMock()
        collection.update_many = AsyncMock()
        collection.update_one = AsyncMock()
        collection.find_one = AsyncMock(return_value=doc)
        with (
            patch.object(service, "_get_release_or_404", AsyncMock(return_value=doc)),
            patch("app.app_releases.service.get_app_releases_collection", return_value=collection),
            patch("app.live.push.notify_app_update_devices", AsyncMock()) as notify_mock,
        ):
            result = await service.set_main_release(str(release_id))
        collection.update_many.assert_not_awaited()
        collection.update_one.assert_not_awaited()
        notify_mock.assert_not_awaited()
        self.assertTrue(result.is_main)

    async def test_trim_keeps_main_and_max_five(self):
        main_id = ObjectId()
        docs = [
            {"_id": ObjectId(), "is_main": False, "gridfs_id": ObjectId()}
            for _ in range(5)
        ]
        docs.insert(0, {"_id": main_id, "is_main": True, "gridfs_id": ObjectId()})
        remaining = list(docs)

        class Cursor:
            def __init__(self, items):
                self._items = items

            def sort(self, *_args, **_kwargs):
                return self

            async def to_list(self, length=None):
                return list(self._items)

        collection = MagicMock()
        collection.find = MagicMock(side_effect=lambda *_a, **_k: Cursor(remaining))

        async def delete_one(query):
            oid = query["_id"]
            remaining[:] = [doc for doc in remaining if doc["_id"] != oid]

        collection.delete_one = AsyncMock(side_effect=delete_one)

        with (
            patch("app.app_releases.service.get_app_releases_collection", return_value=collection),
            patch.object(service, "_delete_release_binary", AsyncMock()),
        ):
            await service._trim_platform_history("android")

        self.assertEqual(len(remaining), 5)
        self.assertTrue(any(doc["_id"] == main_id for doc in remaining))

    async def test_store_app_file_uses_gridfs(self):
        content = b"fake-apk-bytes"
        grid_id = ObjectId()
        bucket = MagicMock()
        bucket.upload_from_stream = AsyncMock(return_value=grid_id)
        with patch("app.app_releases.service.get_app_release_gridfs", return_value=bucket):
            result = await service._store_app_file(
                "android",
                content,
                "PaLaJaba.apk",
                "application/vnd.android.package-archive",
            )
        self.assertEqual(result, grid_id)
        bucket.upload_from_stream.assert_awaited_once()
        args, kwargs = bucket.upload_from_stream.await_args
        self.assertTrue(str(args[0]).endswith(".apk"))
        self.assertEqual(kwargs["metadata"]["platform"], "android")
        self.assertEqual(kwargs["metadata"]["original_filename"], "PaLaJaba.apk")

    def test_platform_prompt_status_needs_download(self):
        main = {
            "_id": ObjectId(),
            "platform": "android",
            "version": "1.0.1",
            "original_filename": "a.apk",
            "size_bytes": 10,
            "is_main": True,
            "uploaded_at": None,
        }
        missing = service._platform_prompt_status(main, None)
        self.assertTrue(missing.needs_download)
        self.assertIsNone(missing.downloaded_version)

        outdated = service._platform_prompt_status(main, {"version": "1.0.0"})
        self.assertTrue(outdated.needs_download)

        current = service._platform_prompt_status(main, {"version": "1.0.1"})
        self.assertFalse(current.needs_download)

    async def test_sync_installed_version_counts_once(self):
        release_id = ObjectId()
        release = {
            "_id": release_id,
            "platform": "android",
            "version": "1.2.0",
            "is_main": True,
        }
        records = MagicMock()
        records.find_one = AsyncMock(return_value=None)
        records.update_one = AsyncMock()
        releases = MagicMock()
        releases.find_one = AsyncMock(return_value=release)
        releases.update_one = AsyncMock()

        with (
            patch(
                "app.app_releases.service.get_app_download_records_collection",
                return_value=records,
            ),
            patch(
                "app.app_releases.service.get_app_releases_collection",
                return_value=releases,
            ),
        ):
            first = await service.sync_installed_version(
                platform="android",
                version="1.2.0",
                user_type="customer",
                user_id="c1",
                device_id="device-abc-001",
            )
            records.find_one = AsyncMock(
                return_value={
                    "_id": ObjectId(),
                    "version": "1.2.0",
                    "release_id": str(release_id),
                    "device_id": "device-abc-001",
                }
            )
            second = await service.sync_installed_version(
                platform="android",
                version="1.2.0",
                user_type="customer",
                user_id="c1",
                device_id="device-abc-001",
            )

        self.assertTrue(first.recorded)
        self.assertTrue(first.counted)
        self.assertEqual(first.release_id, str(release_id))
        self.assertFalse(second.recorded)
        self.assertFalse(second.counted)
        releases.update_one.assert_awaited_once()

    async def test_sync_same_device_not_counted_for_second_account(self):
        release_id = ObjectId()
        release = {
            "_id": release_id,
            "platform": "android",
            "version": "1.2.0",
            "is_main": True,
        }
        device_id = "shared-device-xyz"
        records = MagicMock()
        records.update_one = AsyncMock()
        releases = MagicMock()
        releases.find_one = AsyncMock(return_value=release)
        releases.update_one = AsyncMock()

        # 1) customer: sin registro previo ni device contado
        # 2) seller: sin registro propio, pero el device ya contó esa versión
        records.find_one = AsyncMock(
            side_effect=[
                None,
                None,
                None,
                {
                    "user_type": "customer",
                    "user_id": "c1",
                    "device_id": device_id,
                    "platform": "android",
                    "version": "1.2.0",
                },
            ]
        )

        with (
            patch(
                "app.app_releases.service.get_app_download_records_collection",
                return_value=records,
            ),
            patch(
                "app.app_releases.service.get_app_releases_collection",
                return_value=releases,
            ),
        ):
            customer = await service.sync_installed_version(
                platform="android",
                version="1.2.0",
                user_type="customer",
                user_id="c1",
                device_id=device_id,
            )
            seller = await service.sync_installed_version(
                platform="android",
                version="1.2.0",
                user_type="seller",
                user_id="s1",
                device_id=device_id,
            )

        self.assertTrue(customer.recorded)
        self.assertTrue(customer.counted)
        self.assertTrue(seller.recorded)
        self.assertFalse(seller.counted)
        releases.update_one.assert_awaited_once()


class _AttemptStore:
    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}

    async def find_one(self, query, projection=None):
        return self.docs.get(query["user_key"])

    async def update_one(self, query, update, upsert=False):
        self.docs[query["user_key"]] = update["$set"]


def _request(headers: dict[str, str]) -> Request:
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
        "client": ("203.0.113.8", 1234),
        "server": ("test", 80),
    }
    return Request(scope)


class AppDownloadRateLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_user_can_download_three_times_per_minute(self):
        store = _AttemptStore()
        with patch(
            "app.app_releases.rate_limit.get_app_download_attempts_collection",
            return_value=store,
        ):
            for _ in range(3):
                await rate_limit.enforce_app_download_rate_limit("customer:1")
            with self.assertRaises(HTTPException) as ctx:
                await rate_limit.enforce_app_download_rate_limit("customer:1")
            await rate_limit.enforce_app_download_rate_limit("customer:2")

        self.assertEqual(ctx.exception.status_code, 429)
        self.assertIn("en 1 minuto", ctx.exception.detail)

    def test_the_limit_follows_the_account_or_the_address(self):
        token = create_customer_token(customer_id="abc", full_name="Ana")
        signed_in = _request({"authorization": f"Bearer {token}"})
        guest = _request({})

        self.assertEqual(rate_limit.app_download_actor_key(signed_in), "customer:abc")
        self.assertEqual(rate_limit.app_download_actor_key(guest), "ip:203.0.113.8")


if __name__ == "__main__":
    unittest.main()
