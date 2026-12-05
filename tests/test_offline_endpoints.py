import base64
from unittest.mock import MagicMock

from offline_fixture import PluginCase, magnet


class OfflineEndpoints(PluginCase):
    def test_registered_routes_have_only_current_operations(self):
        routes = {r["path"]: r for r in self.plugin.get_api()}
        self.assertEqual(set(routes), {"/config/load", "/config/save", "/qrcode", "/qrcode/check",
                                       "/cloud/directories", "/sync/start", "/resource/search_resources",
                                       "/sync/manual", "/offline", "/offline/refresh", "/history/retry", "/history/organize",
                                       "/history/clean"})
        self.assertTrue(all(r["auth"] == "bear" for r in routes.values()))
        for name in ("/search/unlock", "/search/preview", "/strm/port_check", "/checkin/{provider}",
                     "/webhook/emby", "/sync/manual/resolve", "/history/upgrade", "/history/play/{item_id}"):
            self.assertNotIn(name, routes)
        self.assertEqual(set(self.plugin.sync.registry.get(k).key for k in ("mikan", "animegarden", "anibt")),
                         {"mikan", "animegarden", "anibt"})
        self.assertEqual([job.id for job in self.plugin._scheduler.get_jobs()].count("offline"), 1)
        for removed in ("share_transfer", "checkin", "upload_file", "move_file", "delete_file"):
            self.assertFalse(hasattr(self.plugin.drive, removed), removed)

    def test_batch_sends_only_distinct_valid_urls_and_returns_partial_failure(self):
        client = self.plugin.drive
        client.client = MagicMock()
        client.is_vip = client._login_checked = True
        client.get_pid_by_path = MagicMock(return_value=9)
        offline = client._get_component(self.mod("drive.p115.offline").OfflineDownloadService)
        object.__setattr__(offline, "get_offline_tasks", MagicMock(return_value=[]))
        client._rate_limited_call = lambda func, *a, **kw: func(*a, **kw)
        client.client.clouddownload_task_add_urls.return_value = {
            "state": True, "data": {"result": [{"info_hash": "A" * 40, "state": True},
                                               {"info_hash": "B" * 40, "state": False}]}}
        base32 = base64.b32encode(bytes.fromhex("A" * 40)).decode()
        uris = [magnet("A") + "&dn=Title", "magnet:?xt=urn:btih:" + base32, magnet("B"), "https://115.com/s/x"]
        accepted, rejected = client.add_offline_downloads_batch([{"url": url} for url in uris], "/Anime", 20)
        self.assertEqual(accepted, ["A" * 40])
        self.assertEqual(set(rejected), {"B" * 40, uris[-1]})
        call = client.client.clouddownload_task_add_urls.call_args.args[0]
        self.assertEqual(call, {"url[0]": uris[0], "url[1]": uris[2], "wp_path_id": 9})
        client.client.clouddownload_task_add_urls.reset_mock()
        offline.get_offline_tasks.return_value = [{"id": "A" * 40, "parent_id": "8"}]
        self.assertFalse(client.add_offline_download(magnet("A"), "/Anime"))
        client.client.clouddownload_task_add_urls.assert_not_called()

    def test_invalid_magnet_never_calls_login_or_directory(self):
        drive = self.plugin.drive
        drive.client = MagicMock()
        drive.check_login = MagicMock()
        self.assertFalse(drive.add_offline_download("https://example.org/a.torrent", "/Anime"))
        drive.check_login.assert_not_called()
        self.assertEqual(drive.client.mock_calls, [])

    def test_config_and_qr_frontend_contract(self):
        routes = {r["path"]: r["endpoint"] for r in self.plugin.get_api()}
        self.assertTrue(routes["/config/load"]()["success"])
        self.plugin.drive.create_qrcode_login = MagicMock(return_value={"uid": "1", "qrcode": "image"})
        self.plugin.drive.check_qrcode_login = MagicMock(return_value={"status": "waiting", "message": "等待扫码"})
        self.assertEqual(routes["/qrcode"]()["data"]["uid"], "1")
        self.assertEqual(routes["/qrcode/check"]({"uid": "1"})["data"]["status"], "waiting")
        self.assertFalse(routes["/config/save"]({"mikan_chinese_re": "["})["success"])
