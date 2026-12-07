import base64
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from offline_fixture import PluginCase, magnet, release


class OfflineEndpoints(PluginCase):
    def test_registered_routes_have_only_current_operations(self):
        routes = {r["path"]: r for r in self.plugin.get_api()}
        self.assertEqual(set(routes), {"/config/load", "/config/save", "/qrcode", "/qrcode/check",
                                       "/cloud/directories", "/sync/start", "/resource/search_resources",
                                       "/sync/manual", "/offline", "/offline/refresh", "/history/retry", "/history/organize",
                                       "/history/clean", "/history/redownload", "/history/research", "/history/delete"})
        self.assertTrue(all(r["auth"] == "bear" for r in routes.values()))
        for name in ("/search/unlock", "/search/preview", "/strm/port_check", "/checkin/{provider}",
                     "/webhook/emby", "/sync/manual/resolve", "/history/upgrade", "/history/play/{item_id}"):
            self.assertNotIn(name, routes)
        self.assertEqual(set(self.plugin.sync.registry.get(k).key for k in ("mikan", "animegarden", "anibt")),
                         {"mikan", "animegarden", "anibt"})
        self.assertEqual([job.id for job in self.plugin._scheduler.get_jobs()].count("offline"), 1)
        for removed in ("share_transfer", "checkin", "upload_file", "move_file", "delete_file"):
            self.assertFalse(hasattr(self.plugin.drive, removed), removed)

    def test_redownload_replaces_only_matching_task_and_resets_organization(self):
        queue = self.plugin.queue
        target = {"identity": [3, "电视剧", "themoviedb:123", 1], "episodes": [1]}
        queue.submit(magnet("A"), "Example", target)
        self.drive.add_offline_download.reset_mock()
        row = queue.history.list_all()[0]
        row.update(status="completed", completed_task={"file_id": "42"},
                   organize={"root": "/Library", "state": "done", "actions": [], "cleaned": True})
        row["targets"][0]["applied"] = True
        queue.history.put_record(row)
        record_id = row["record_id"]
        self.assertTrue(self.plugin.history()["data"][0]["can_redownload"])

        remote = {"id": "A" * 40, "state": "completed", "file_id": "42", "parent_id": "9"}
        self.drive.get_offline_task_list_snapshot.return_value = {"refresh_ok": True, "tasks": [remote]}
        self.drive.get_pid_by_path.return_value = "8"
        self.assertFalse(self.plugin.redownload({"record_id": record_id})["success"])
        self.drive.remove_offline_task_record.assert_not_called()
        self.drive.add_offline_download.assert_not_called()

        self.drive.get_pid_by_path.return_value = "9"
        self.assertTrue(self.plugin.redownload({"record_id": record_id})["success"])
        self.assertFalse(self.plugin.redownload({"record_id": record_id})["success"])
        self.drive.remove_offline_task_record.assert_called_once_with("A" * 40)
        self.drive.add_offline_download.assert_called_once_with(magnet("A"), row["save_path"])
        updated = queue.history.get_record(record_id)
        self.assertEqual(updated["status"], "queued")
        self.assertEqual(updated["organize"], {"root": "/Library", "state": "waiting"})
        self.assertEqual(updated["targets"], [target])
        self.assertNotIn("completed_task", updated)

    def test_redownload_rejected_by_115_can_be_retried(self):
        queue = self.plugin.queue
        target = {"identity": [3, "电视剧", "themoviedb:123", 1], "episodes": [1]}
        queue.submit(magnet("A"), "Example", target)
        row = queue.history.list_all()[0]
        row["status"] = "completed"
        queue.history.put_record(row)
        payload = {"record_id": row["record_id"]}
        self.drive.add_offline_download.side_effect = [False, True]

        self.assertFalse(self.plugin.redownload(payload)["success"])
        self.assertTrue(self.plugin.history()["data"][0]["retryable"])
        self.assertTrue(self.plugin.retry(payload)["success"])
        self.assertEqual(queue.history.get_record(row["record_id"])["status"], "queued")
        self.drive.remove_offline_task_record.assert_not_called()

    def test_redownload_legacy_task_uses_current_finished_organization_root(self) -> None:
        """
        旧任务可使用当前完结整理目录，并沿用原下载目录
        """
        self.assertTrue(self.plugin.save_settings({"profiles": {"finished": {"p115_media_path": "/Library/完结"}}})["success"])
        queue = self.plugin.queue
        queue.drive = self.drive
        target = {"identity": [3, "电视剧", "themoviedb:123", 2], "episodes": [1]}
        queue.submit(magnet("A"), "Example", target, destination=("/Original", "/OldLibrary"))
        row = queue.history.list_all()[0]
        row.pop("profile")
        row.update(status="completed", organize={"root": "/OldLibrary", "state": "done", "actions": ["old"]})
        queue.history.put_record(row)
        self.drive.add_offline_download.reset_mock()
        payload = {"record_id": row["record_id"]}
        self.assertFalse(self.plugin.redownload({**payload, "organize_profile": "wrong"})["success"])
        self.assertFalse(self.plugin.redownload({**payload, "organize_profile": "movie"})["success"])
        self.drive.add_offline_download.assert_not_called()
        self.assertEqual(queue.history.get_record(row["record_id"]), row)

        self.assertEqual(self.plugin.history()["organize_paths"]["finished"], "/Library/完结")
        self.assertTrue(self.plugin.redownload({**payload, "organize_profile": "finished"})["success"])
        self.drive.add_offline_download.assert_called_once_with(magnet("A"), "/Original")
        updated = queue.history.get_record(row["record_id"])
        self.assertEqual(updated["organize"], {"root": "/Library/完结", "state": "waiting"})
        self.assertEqual(updated["targets"], [target])

    def test_research_completed_subscription_and_submit_only_matched_alternative(self):
        self.assertTrue(self.plugin.save_settings({"profiles": {"finished": {"p115_media_path": "/Library/完结"}}})["success"])
        self.oper.get.return_value = None
        target = {"identity": [3, "电视剧", "themoviedb:123", 1], "episodes": [3],
                  "media": {"title": "Example Show", "type": "电视剧", "season": 1}}
        queue = self.plugin.queue
        queue.drive = self.drive
        queue.submit(magnet("A"), "Original", target, destination=("/Original", "/Library"))
        row = queue.history.list_all()[0]
        row["status"] = "completed"
        queue.history.put_record(row)
        self.drive.add_offline_download.reset_mock()
        self.candidates([release("A", "LoliHouse", 3), release("B", "SweetSub", 3),
                         release("C", "SweetSub", 4), release("D", "DBD-Raws", 3)])
        payload = {"record_id": row["record_id"]}
        self.assertTrue(self.plugin.history()["data"][0]["can_research"])
        result = self.plugin.research_history(payload)
        self.assertEqual([(item["url"], item["matched_episodes"]) for item in result["data"]],
                         [(magnet("B"), [3])])
        self.drive.add_offline_download.assert_not_called()
        for url in (magnet("A"), magnet("C"), magnet("D")):
            self.assertFalse(self.plugin.research_history({**payload, "target_index": 0, "url": url})["success"])

        selection = {**payload, "target_index": 0, "url": magnet("B")}
        self.assertTrue(self.plugin.research_history({**selection, "organize_profile": "finished"})["success"])
        self.assertFalse(self.plugin.research_history(selection)["success"])
        self.drive.add_offline_download.assert_called_once_with(magnet("B"), "/Original")
        self.drive.remove_offline_task_record.assert_not_called()
        self.assertEqual(queue.history.get_record(row["record_id"]), row)
        new = queue.history.get_record(f"115:{queue.account}:" + "B" * 40)
        self.assertEqual(new["organize"]["root"], "/Library/完结")
        self.assertEqual(new["targets"][0]["episodes"], [3])

    def test_history_search_restores_legacy_season_and_ignores_reused_id(self):
        queue = self.plugin.queue
        old_target = {"identity": [3, "电视剧", "themoviedb:123", 2], "episodes": [2]}
        queue.submit(magnet("A"), "Original", old_target)
        row = queue.history.list_all()[0]
        row.update(profile=None, status="completed")
        queue.history.put_record(row)
        self.oper.get.return_value = SimpleNamespace(id=3, tmdbid=123, type="电视剧", season=1)
        current = SimpleNamespace(id=6, tmdbid=123, type="电视剧", season=2, name="Example", total_episode=4)
        self.oper.list.return_value = [self.oper.get.return_value, current]
        media = SimpleNamespace(title="Example", type=self.module.MediaType.TV, status="Ended")
        candidate = {"url": magnet("B"), "title": "Example S02 01-04", "episodes": [1, 2, 3, 4]}
        payload = {"record_id": row["record_id"], "include_extra": True}
        with patch.object(self.module, "subscription_media", return_value=media) as resolve, \
                patch.object(self.plugin.sync, "search", return_value=[candidate]) as search:
            self.assertTrue(self.plugin.history()["data"][0]["can_research"])
            result = self.plugin.research_history(payload)
            self.assertEqual(result["data"][0]["matched_episodes"], [2])
            self.assertEqual(set(result["sources"]), {"mikan", "animegarden", "anibt"})
            query = search.call_args.args[0]
            self.assertIs(query.subscribe, current)
            self.assertEqual((query.profile, query.season, query.season_episodes), ("finished", 2, (1, 2, 3, 4)))
            self.assertTrue(search.call_args.kwargs["include_extra"])
            resolve.assert_called_once_with(current)

    def test_history_search_resolves_legacy_identity_without_live_subscription(self):
        queue = self.plugin.queue
        queue.submit(magnet("A"), "Original", {"identity": [3, "电视剧", "themoviedb:123", 2], "episodes": [2]})
        row = queue.history.list_all()[0]
        row.update(profile=None, status="completed")
        queue.history.put_record(row)
        self.oper.get.return_value = None
        self.oper.list.return_value = []
        media = SimpleNamespace(title="Example", type=self.module.MediaType.TV, status="Ended", seasons={2: [1, 2]})
        with patch.object(self.module, "recognize_media", return_value=media) as recognize, \
                patch.object(self.plugin.sync, "search", return_value=[]) as search:
            self.assertTrue(self.plugin.research_history({"record_id": row["record_id"]})["success"])
            self.assertEqual(recognize.call_args.kwargs["media_id"], "123")
            self.assertEqual(search.call_args.args[0].profile, "finished")

    def test_delete_only_selected_finished_record(self):
        queue = self.plugin.queue
        for letter in "ABC":
            queue.submit(magnet(letter), letter)
        rows = {row["title"]: row for row in queue.history.list_all()}
        rows["A"]["status"] = "completed"
        rows["C"].update(status="failed", account="other")
        for row in rows.values():
            queue.history.put_record(row)
        for letter in "BC":
            self.assertFalse(self.plugin.delete_history({"record_id": rows[letter]["record_id"]})["success"])
        self.assertTrue(self.plugin.delete_history({"record_id": rows["A"]["record_id"]})["success"])
        self.assertEqual({row["title"] for row in queue.history.list_all()}, {"B", "C"})
        self.drive.remove_offline_task_record.assert_not_called()

    def test_subscription_search_respects_owner_and_submits_matched_target(self):
        self.oper.get.return_value = SimpleNamespace(
            id=7, username="owner", state="R", name="Example", type="电视剧", tmdbid=123, season=1,
            total_episode=4,
        )
        payload = {"subscribe_id": 7}
        other = SimpleNamespace(name="other", is_superuser=False)
        owner = SimpleNamespace(name="owner", is_superuser=False)
        self.assertFalse(self.plugin.search_subscription(payload, other)["success"])
        media = SimpleNamespace(title="Example", type=self.module.MediaType.TV)
        candidate = {"url": magnet("B"), "title": "Episode 2", "episodes": [2]}
        with patch.object(self.module, "subscription_media", return_value=media), \
                patch.object(self.plugin.sync, "search", return_value=[candidate]) as search:
            self.assertEqual(self.plugin.search_subscription(payload, owner)["data"][0]["matched_episodes"], [2])
            self.assertIs(search.call_args.args[0].subscribe, self.oper.get.return_value)
            self.assertFalse(self.plugin.search_subscription({**payload, "url": magnet("C")}, owner)["success"])
            self.assertTrue(self.plugin.search_subscription({**payload, "url": magnet("B")}, owner)["success"])
            target = self.plugin.queue.history.list_all()[0]["targets"][0]
            self.assertEqual(target["identity"], [7, "电视剧", "themoviedb:123", 1])
            self.assertEqual(target["episodes"], [2])

    def test_remove_offline_task_preserves_files(self):
        client = self.plugin.drive
        client.client = MagicMock()
        client._rate_limited_call = lambda func, *args, **kwargs: func(*args, **kwargs)
        offline = self.mod("drive.p115.offline")
        with patch.object(offline, "check_response", create=True):
            client.remove_offline_task_record("A" * 40)
        self.assertEqual(client.client.clouddownload_task_del.call_args.args[0], {"hash[0]": "a" * 40, "flag": 0})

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

    def test_reuse_strmhelper_cookie_tracks_rotation_and_keeps_local_config(self):
        own_cookie = self.plugin.get_config()["cookies"]
        own_account = self.plugin.queue.account
        self.host_config.assert_not_called()
        self.assertFalse(self.plugin.save_settings({"reuse_strmhelper_cookie": True})["success"])
        self.assertEqual(self.plugin.queue.account, own_account)

        shared = {"cookies": "UID=456_A1; CID=first"}
        self.host_config.return_value = shared
        self.assertTrue(self.plugin.save_settings({"reuse_strmhelper_cookie": True})["success"])
        self.host_config.assert_called_with(plugin_id="P115StrmHelper")
        self.assertEqual(self.plugin.drive.cookies, shared["cookies"])
        self.assertEqual(self.plugin.settings_page()["data"]["cookies"], own_cookie)
        self.assertEqual(self.plugin.store.load_config()["cookies"], own_cookie)
        account = self.plugin.queue.account
        self.assertNotEqual(account, own_account)

        shared["cookies"] = "UID=456_A1; CID=rotated"
        self.plugin.history()
        self.assertEqual(self.plugin.drive.cookies, shared["cookies"])
        self.assertEqual(self.plugin.queue.account, account)

        shared["cookies"] = "UID=789_A1; CID=other"
        self.plugin.history()
        self.assertNotEqual(self.plugin.queue.account, account)
        self.host_config.return_value = None
        self.plugin.history()
        self.assertEqual(self.plugin.queue.account, "")

        self.assertTrue(self.plugin.save_settings({"reuse_strmhelper_cookie": False})["success"])
        self.assertEqual(self.plugin.drive.cookies, own_cookie)
        self.assertEqual(self.plugin.queue.account, own_account)
