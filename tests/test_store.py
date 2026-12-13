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

    def test_job_lifecycle_and_idempotent_finish(self) -> None:
        sent = self.store.send(
            "alpha",
            "beta",
            "run this",
            job_owner="alpha",
            job_worker="beta",
        )
        job_id = sent["job"]["id"]
        self.assertEqual(sent["job"]["status"], "queued")
        started = self.store.start_job(job_id)
        self.assertTrue(started["ok"])
        self.assertEqual(started["job"]["status"], "running")
        finished = self.store.finish_job(job_id, "done")
        self.assertTrue(finished["ok"])
        self.assertEqual(finished["job"]["status"], "succeeded")
        self.assertEqual(finished["message"]["body"], "done")
        again = self.store.finish_job(job_id, "different")
        self.assertTrue(again["idempotent"])
        self.assertEqual(again["message"]["id"], finished["message"]["id"])

    def test_replace_refused_while_running(self) -> None:
        sent = self.store.send(
            "alpha",
            "beta",
            "run this",
            job_owner="alpha",
            job_worker="beta",
        )
        job_id = sent["job"]["id"]
        self.store.start_job(job_id)
        replaced = self.store.send(
            "alpha", "beta", "new task", replace=True
        )
        self.assertFalse(replaced["ok"])
        self.assertEqual(replaced["error"], "job_running")
        self.assertEqual(replaced["job"]["status"], "running")

    def test_recover_running_job_as_unknown(self) -> None:
        sent = self.store.send(
            "alpha",
            "beta",
            "run this",
            job_owner="alpha",
            job_worker="beta",
        )
        self.store.start_job(sent["job"]["id"])
        second = BridgeStore(self.store.path)
        try:
            self.assertEqual(second.recovered_jobs, 1)
            self.assertEqual(second.jobs()[0]["status"], "unknown")
            self.assertEqual(
                second.jobs()[0]["error_code"], "interrupted"
            )
        finally:
            second.close()

    def test_long_result_is_retrievable(self) -> None:
        sent = self.store.send(
            "alpha",
            "beta",
            "run this",
            job_owner="alpha",
            job_worker="beta",
        )
        job_id = sent["job"]["id"]
        self.store.start_job(job_id)
        long_text = "x" * 9000
        result_id = self.store.save_result(long_text)
        finished = self.store.finish_job(job_id, "short", result_id)
        self.assertTrue(finished["ok"])
        self.assertEqual(finished["job"]["result_id"], result_id)
        self.assertEqual(self.store.get_result(result_id)["body"], long_text)

    def test_reply_idempotent(self) -> None:
        sent = self.store.send("alpha", "beta", "please review")
        msg_id = sent["message"]["id"]
        first = self.store.reply("beta", msg_id, "one")
        second = self.store.reply("beta", msg_id, "two")
        self.assertEqual(first["message"]["id"], second["message"]["id"])
        self.assertTrue(second["idempotent"])
        replies = [
            m for m in self.store.inbox("alpha") if m["reply_to"] == msg_id
        ]
        self.assertEqual(len(replies), 1)

    def test_worker_flag(self) -> None:
        peer = self.store.register("gamma", worker=True)
        self.assertTrue(peer["worker"])
        listed = next(
            p for p in self.store.peers() if p["name"] == "gamma"
        )
        self.assertTrue(listed["worker"])

    def test_cancel_running_job(self) -> None:
        sent = self.store.send(
            "alpha",
            "beta",
            "run this",
            job_owner="alpha",
            job_worker="beta",
        )
        job_id = sent["job"]["id"]
        self.store.start_job(job_id)
        cancelled = self.store.request_cancel(job_id)
        self.assertTrue(cancelled["ok"])
        finished = self.store.finish_job(job_id, "should not be stored")
        self.assertTrue(finished.get("cancelled"))
        self.assertEqual(finished["job"]["status"], "cancelled")
        self.assertIsNone(finished["job"]["reply_message_id"])
        self.assertEqual(
            self.store.inbox("beta", include_acked=True)[0]["status"],
            "acked",
        )

    def test_cancel_before_start(self) -> None:
        sent = self.store.send(
            "alpha",
            "beta",
            "run this",
            job_owner="alpha",
            job_worker="beta",
        )
        job_id = sent["job"]["id"]
        self.store.request_cancel(job_id)
        started = self.store.start_job(job_id)
        self.assertFalse(started["ok"])
        self.assertEqual(started["error"], "job_cancelled")
        self.assertEqual(started["job"]["status"], "cancelled")

    def test_active_jobs(self) -> None:
        self.assertEqual(self.store.active_jobs(), 0)
        sent = self.store.send(
            "alpha",
            "beta",
            "run this",
            job_owner="alpha",
            job_worker="beta",
        )
        job_id = sent["job"]["id"]
        self.assertEqual(self.store.active_jobs(), 1)
        self.store.start_job(job_id)
        self.assertEqual(self.store.active_jobs(), 1)
        self.store.finish_job(job_id, "done")
        self.assertEqual(self.store.active_jobs(), 0)

    def test_unknown_peer(self) -> None:
        with self.assertRaises(BridgeError):
            self.store.send("alpha", "nobody", "hi")


if __name__ == "__main__":
    unittest.main()
