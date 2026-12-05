import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from offline_fixture import PluginCase, magnet


class OfflineOrganizationTest(PluginCase):
    def test_completed_task_moves_its_video_and_sidecar_only(self):
        plugin = self.plugin
        plugin.queue.library = "/Library"
        plugin.queue.submit(magnet("C"), "Example", {"identity": [7, "电视剧", "123", 1], "episodes": [3],
                                                  "media": {"title": "Example", "type": "电视剧", "season": 1}})
        drive = self.drive
        drive.get_offline_task_list_snapshot.return_value = {"refresh_ok": True, "tasks": [
            {"id": "C" * 40, "file_id": "11", "parent_id": "9", "state": "completed"}]}
        drive.list_files_by_cid_checked.side_effect = lambda cid: (True, {
            "9": [{"id": "11", "name": "Pack", "is_dir": True}, {"id": "99", "name": "Other.mkv"}],
            "11": [{"id": "12", "name": "Example.S01E03.mkv"}, {"id": "13", "name": "Example.S01E03.zh.srt"}],
        }[cid])
        manager = MagicMock()
        manager.recommend_name.return_value = "Example/Season 1/Example - S01E03.mkv"
        with patch.dict(sys.modules, {"app.modules.filemanager": SimpleNamespace(FileManagerModule=manager)}):
            plugin.refresh()
            plugin.refresh()
        self.assertEqual([call.args for call in drive.place_item.call_args_list], [
            ("12", "11", "/Library/电视剧/Example/Season 1", "Example - S01E03.mkv"),
            ("13", "11", "/Library/电视剧/Example/Season 1", "Example - S01E03.zh.srt")])
        self.assertEqual(plugin.history()["data"][0]["organization"], "已整理")

    def test_name_collision_does_not_move(self):
        service = self.mod("drive.p115.files").P115FileService(self.drive)
        self.drive.get_pid_by_path.return_value = 9
        with patch.object(type(service), "list_files_by_cid_checked", return_value=(True, [{"id": "22", "name": "show.mkv"}])):
            with self.assertRaisesRegex(ValueError, "同名"):
                service.place_item("19", "8", "/Library", "show.mkv")
        self.drive._rate_limited_call.assert_not_called()

    def test_manual_action_recovers_old_completed_record_without_resubmission(self):
        plugin = self.plugin
        plugin._applied_config["p115_media_path"] = "/Library"
        plugin.queue.submit(magnet("C"))
        row = plugin.store.repositories.history.list_all()[0]
        row["status"] = "completed"
        plugin.store.repositories.history.put_record(row)
        self.assertTrue(plugin.history()["data"][0]["can_organize"])
        self.assertFalse(plugin.organize_history(row)["success"])
        self.drive.get_offline_task_list_snapshot.return_value = {"refresh_ok": True, "tasks": [
            {"id": "C" * 40, "state": "completed", "parent_id": "9", "file_id": "11"}]}
        with patch("test_cloudsubscribe_v2.core.offline.task_files", return_value=[]), patch(
                "test_cloudsubscribe_v2.core.offline.build_plan", return_value=[("11", "9", "/Library/电影", "A.mkv")]):
            self.assertTrue(plugin.organize_history(row)["success"])
            self.assertFalse(plugin.organize_history(row)["success"])
        self.drive.place_item.assert_called_once()
        self.drive.add_offline_download.assert_called_once()
