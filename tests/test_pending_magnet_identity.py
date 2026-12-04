import base64
from concurrent.futures import ThreadPoolExecutor

from offline_fixture import PluginCase, magnet


class PendingMagnetIdentity(PluginCase):
    def test_parameter_order_encodings_and_concurrent_deduplication(self):
        digest = "12" * 20
        base32 = base64.b32encode(bytes.fromhex(digest)).decode()
        urls = [f"magnet:?dn=Hello&xt=urn:btih:{base32}&tr=https%3A%2F%2Fexample.org",
                f"magnet:?xt=urn:btih:{digest}"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.plugin.submit, [{"url": url} for url in urls * 3]))
        self.assertTrue(all(result["success"] for result in results))
        self.drive.add_offline_download.assert_called_once()
        self.assertIn(self.drive.add_offline_download.call_args.args[0], urls)
        self.assertEqual(len(self.plugin.history()["data"]), 1)

    def test_unknown_state_and_unsupported_links(self):
        bad = ["https://115.com/s/abc", "ed2k://x", "https://x/a.torrent", "A" * 40,
               magnet("G"), magnet("A") + "Z", "magnet:?dn=urn:btih:" + "A" * 40]
        values = [{"url": url, "resource_type": "magnet"} for url in bad + [magnet("A")]]
        result = self.plugin.submit({"resources": values})
        self.assertEqual([i["success"] for i in result["data"]], [False] * len(bad) + [True])
        self.drive.add_offline_download.assert_called_once_with(magnet("A"), "/Anime")
        self.plugin.refresh()
        self.assertEqual(self.plugin.history()["data"][0]["status"], "queued")
        self.state("A" * 40, "running")
        self.assertEqual(self.plugin.refresh()["data"][0]["status"], "running")

    def test_legacy_history_readonly_and_configuration_upgrade(self):
        legacy = {"record_id": "old", "share_url": "https://115.com/s/old", "title": "旧记录"}
        self.plugin.store.repositories.history.put_record(legacy)
        self.assertFalse(self.plugin.retry(legacy)["success"])
        self.assertFalse(self.plugin.history()["data"][0]["retryable"])
        result = self.plugin.save_settings({"cloud_drive": "quark", "quark_cookie": "unused",
                                            "mikan_fansub_order": [r"\bANI\b|ANi"]})
        self.assertTrue(result["success"])
        self.plugin.init_plugin()
        config = self.plugin.get_config()
        self.assertNotIn("cloud_drive", config)
        self.assertNotIn("quark_cookie", config)
        self.assertEqual(config["p115_transfer_path"], "/Anime")
        self.assertTrue(config["cookies"].startswith("UID=123"))
        self.assertEqual(config["mikan_fansub_order"], [self.mod("search.subs_filter").ANI_PATTERN])
        self.assertEqual(self.plugin.history()["data"][0]["title"], "旧记录")
        self.drive.add_offline_download.assert_not_called()

    def test_retry_failed_only_on_original_account_and_directory(self):
        self.drive.add_offline_download.return_value = False
        self.assertFalse(self.plugin.submit({"url": magnet("A")})["success"])
        row = self.plugin.history()["data"][0]
        self.drive.get_offline_task_list_snapshot.return_value = {
            "refresh_ok": True, "tasks": [{"id": "A" * 40, "failed": True, "parent_id": "99"}]}
        self.assertFalse(self.plugin.retry(row)["success"])
        self.drive.restart_offline_task.assert_not_called()
        self.plugin.save_settings({"cookies": "UID=999_A1"})
        self.assertFalse(self.plugin.retry(row)["success"])
