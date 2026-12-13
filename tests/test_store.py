import tempfile
import unittest
from pathlib import Path

from dsh_bridge.store import BridgeError, BridgeStore


class BridgeStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = BridgeStore(Path(self.tmp.name) / "bridge.db")
        self.store.register("alpha", "builds the API", "writing tests")
        self.store.register("beta", "owns the database", "migrations")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_register_and_peers(self) -> None:
        peers = self.store.peers()
        self.assertEqual([p["name"] for p in peers], ["alpha", "beta"])
        self.assertEqual(peers[0]["charter"], "builds the API")

    def test_one_pending_per_sender_peer(self) -> None:
        first = self.store.send("alpha", "beta", "first")
        self.assertTrue(first["ok"])
        second = self.store.send("alpha", "beta", "second")
        self.assertFalse(second["ok"])
        self.assertEqual(second["error"], "pending_exists")
        self.assertEqual(second["pending"]["body"], "first")

    def test_replace_supersedes(self) -> None:
        first = self.store.send("alpha", "beta", "first")
        second = self.store.send("alpha", "beta", "second", replace=True)
        self.assertTrue(second["ok"])
        messages = self.store.inbox("beta")
        self.assertEqual([m["body"] for m in messages], ["second"])
        self.assertEqual(
            self.store.status()["messages"].get("superseded"), 1
        )

    def test_inbox_ack_reply(self) -> None:
        sent = self.store.send("alpha", "beta", "please review")
        msg_id = sent["message"]["id"]
        inbox = self.store.inbox("beta")
        self.assertEqual(inbox[0]["status"], "delivered")
        reply = self.store.reply("beta", msg_id, "reviewed")
        self.assertTrue(reply["ok"])
        self.store.ack("alpha", reply["message"]["id"])
        self.assertEqual(
            self.store.inbox("beta", include_acked=True)[0]["status"], "acked"
        )

    def test_unknown_peer(self) -> None:
        with self.assertRaises(BridgeError):
            self.store.send("alpha", "nobody", "hi")


if __name__ == "__main__":
    unittest.main()

