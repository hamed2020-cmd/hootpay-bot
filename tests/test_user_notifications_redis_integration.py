"""Redis integration tests for the persistent user notification inbox.

These tests use only a disposable REDIS_TEST_URL database and never touch user balances.
"""
import json
import os
import unittest
from uuid import uuid4

import redis

import api.index as bot


class UserNotificationsRedisIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.environ.get("REDIS_TEST_URL")
        if not url:
            raise unittest.SkipTest("REDIS_TEST_URL is not configured")
        cls.client = redis.Redis.from_url(url, decode_responses=True)
        cls.client.ping()

    def setUp(self):
        self.key = "test:user-notifications:" + uuid4().hex

    def tearDown(self):
        self.client.delete(self.key)

    def add(self, notification):
        return self.client.eval(
            bot.NOTIFICATION_ADD_LUA,
            1,
            self.key,
            json.dumps(notification, ensure_ascii=False, separators=(",", ":")),
        )

    def test_inbox_keeps_only_five_newest_notifications_in_newest_first_order(self):
        for number in range(1, 7):
            result = self.add({
                "id": str(number),
                "message": f"notification {number}",
                "created_at": number,
                "read": False,
            })
            self.assertEqual(result, min(number, 5))

        stored = json.loads(self.client.get(self.key))
        self.assertEqual([item["id"] for item in stored], ["6", "5", "4", "3", "2"])
        self.assertEqual(len(stored), 5)

    def test_mark_read_changes_only_the_matching_notification(self):
        self.add({"id": "old", "message": "old", "read": False})
        self.add({"id": "new", "message": "new", "read": False})

        changed = self.client.eval(
            bot.NOTIFICATION_MARK_READ_LUA, 1, self.key, "old"
        )
        stored = json.loads(self.client.get(self.key))

        self.assertEqual(changed, 1)
        self.assertEqual(stored[0]["read"], False)
        self.assertEqual(stored[1]["read"], True)

        unchanged = self.client.eval(
            bot.NOTIFICATION_MARK_READ_LUA, 1, self.key, "old"
        )
        self.assertEqual(unchanged, 0)

    def test_corrupt_existing_inbox_fails_closed_without_overwriting_data(self):
        self.client.set(self.key, "{not valid json")
        result = self.add({
            "id": "new",
            "message": "must not overwrite corrupt data",
            "read": False,
        })

        self.assertEqual(result, -1)
        self.assertEqual(self.client.get(self.key), "{not valid json")

    def test_mark_read_of_missing_notification_does_not_change_inbox(self):
        self.add({"id": "only", "message": "only", "read": False})
        before = self.client.get(self.key)

        result = self.client.eval(
            bot.NOTIFICATION_MARK_READ_LUA, 1, self.key, "missing"
        )

        self.assertEqual(result, 0)
        self.assertEqual(self.client.get(self.key), before)


if __name__ == "__main__":
    unittest.main()
