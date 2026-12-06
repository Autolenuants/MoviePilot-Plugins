from importlib import import_module
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from offline_fixture import PluginCase, magnet


class OfflineOrganizationTest(PluginCase):
    def test_completed_task_moves_its_video_and_sidecar_only(self):
        plugin = self.plugin
        plugin.queue.library = "/Library"
        plugin.queue.submit(magnet("C"), "Example", {"identity": [7, "电视剧", "123", 1], "episodes": [3],
                                                  "media": {"title": "示例动画", "type": "电视剧", "season": 1, "year": "2024"}})
        drive = self.drive
        drive.get_offline_task_list_snapshot.return_value = {"refresh_ok": True, "tasks": [
            {"id": "C" * 40, "file_id": "11", "parent_id": "9", "state": "completed"}]}
        drive.list_files_by_cid_checked.side_effect = lambda cid: (True, {
            "9": [{"id": "11", "name": "Pack", "is_dir": True}, {"id": "99", "name": "Other.mkv"}],
            "11": [{"id": "12", "name": "[Sakurato.Sub&FS-Raw] Example [03v2][1080p].mkv"}, {"id": "13", "name": "[Sakurato.Sub&FS-Raw] Example [03v2][1080p].zh.srt"}],
        }[cid])
        drive.clean_task_directories.return_value = 2
        manager = MagicMock()
        manager.recommend_name.return_value = None
        with patch.dict(sys.modules, {"app.modules.filemanager": SimpleNamespace(FileManagerModule=manager)}):
            plugin.refresh()
            plugin.refresh()
        self.assertEqual([call.args for call in drive.place_item.call_args_list], [
            ("12", "11", "/Library/电视剧/示例动画 (2024)/Season 1", "示例动画 - S01E03.mkv"),
            ("13", "11", "/Library/电视剧/示例动画 (2024)/Season 1", "示例动画 - S01E03.zh.srt")])
        self.assertEqual(plugin.history()["data"][0]["organization"], "已整理，已清理 2 个空目录")
        drive.clean_task_directories.assert_called_once()

    def test_dbd_season_pack_recognized_once_and_resumed_after_move_failure(self):
        from app.schemas.types import MediaType

        plugin = self.plugin
        queue = plugin.queue
        queue.library = "/Library"
        queue.submit(magnet("D"), "BanG Dream!", {
            "identity": [7, "电视剧", "themoviedb:69236", 3], "episodes": list(range(1, 14)),
            "media": {"title": "梦想协奏曲", "type": "电视剧", "season": 3, "tmdb_id": 69236},
        })
        self.drive.get_offline_task_list_snapshot.return_value = {"refresh_ok": True, "tasks": [
            {"id": "D" * 40, "file_id": "11", "parent_id": "9", "state": "completed"}]}
        pack = [{"id": str(100 + ep), "name": f"[DBD-Raws][BanG Dream! 3rd Season][{ep:02d}][1080p].mkv"}
                for ep in range(1, 14)]
        pack.append({"id": "200", "name": "特典映像", "is_dir": True})
        tree = {"9": [{"id": "11", "name": "全集", "is_dir": True}], "11": pack}
        self.drive.list_files_by_cid_checked.side_effect = lambda cid: (True, tree[cid])
        self.drive.clean_task_directories.return_value = 0
        self.drive.place_item.side_effect = [None, RuntimeError("目标目录存在同名文件")]
        recognized = SimpleNamespace(title="梦想协奏曲", year=2017, type=MediaType.TV)
        manager = MagicMock()
        manager.recommend_name.return_value = None
        with patch.dict(sys.modules, {"app.modules.filemanager": SimpleNamespace(FileManagerModule=manager)}), patch.object(
                self.mod("core.organize"), "recognize_media", return_value=recognized) as lookup:
            plugin.refresh()
            row = queue.history.list_all()[0]
            self.assertIn("已完成 1/13 项", row["organize"]["message"])
            first_id = self.drive.place_item.call_args_list[0].args[0]
            self.drive.place_item.side_effect = None
            self.assertTrue(plugin.retry(row)["success"])
            lookup.assert_called_once()
        calls = [call.args for call in self.drive.place_item.call_args_list]
        self.assertEqual(sum(action[0] == first_id for action in calls), 1)
        self.assertEqual({action[3] for action in calls}, {f"梦想协奏曲 - S03E{ep:02d}.mkv" for ep in range(1, 14)})

    def test_manual_movie_uses_recognized_chinese_title_in_selected_directory(self):
        from app.schemas.types import MediaType
        module = self.mod("core.organize")
        meta = SimpleNamespace(name="Your Name", type=MediaType.MOVIE, year=None)
        media = SimpleNamespace(title="Your Name", tw_title="你的名字", type=MediaType.MOVIE, year=2016)
        manager = MagicMock()
        manager.recommend_name.return_value = None
        with patch("app.core.metainfo.MetaInfo", return_value=meta), patch.object(
            module, "recognize_media", return_value=media
        ), patch.dict(sys.modules, {"app.modules.filemanager": SimpleNamespace(FileManagerModule=manager)}):
            actions = module.build_plan([("12", "11", "Your.Name.mkv")], "/动漫", {})
        self.assertEqual(actions, [("12", "11", "/动漫/电影/你的名字 (2016)", "你的名字 (2016).mkv")])

    def test_platform_template_and_configured_root_take_precedence(self):
        from app.schemas.types import MediaType
        manager = MagicMock()
        manager.recommend_name.return_value = "作品 (2023)/第一季/第03集.1080p.mkv"
        trans = MagicMock()
        trans.return_value.get_dest_dir.return_value = "/动漫"
        modules = {"app.modules.filemanager": SimpleNamespace(FileManagerModule=manager),
                   "app.modules.filemanager.transhandler": SimpleNamespace(TransHandler=trans)}
        with patch.dict(sys.modules, modules):
            naming = import_module("test_cloudsubscribe_v2.core.naming")
            media = SimpleNamespace(type=MediaType.TV, title="English", year="2020")
            sub = SimpleNamespace(name="作品", year="2023")
            with patch.object(naming, "DirectoryHelper", MagicMock()):
                path = naming.SyncNamingService()._platform_rename_path("/动漫", sub, media, "Example.mkv", 1, 3)
        self.assertEqual(str(path), "/动漫/作品 (2023)/第一季/第03集.1080p.mkv")
        effective = manager.recommend_name.call_args.args[1]
        self.assertEqual((effective.title, effective.year), ("作品", "2023"))

    def test_v3_template_receives_tmdb_episode_titles_once_per_season(self) -> None:
        """
        V3 重命名模板收到对应季的 TMDB 分集信息，视频与字幕使用同一集标题
        """
        from app.schemas.types import MediaType

        module = self.mod("core.organize")
        media = {"title": "示例动画", "type": MediaType.TV.value, "season": 2, "tmdb_id": 123}
        recognized = SimpleNamespace(type=MediaType.TV, title="示例动画", year=2024, tmdb_id=123,
                                     season=1, episode_group="episode-group")
        episodes = [SimpleNamespace(episode_number=9, name="真正的第九集标题"),
                    SimpleNamespace(episode_number=10, name="另一集标题")]
        tmdb = MagicMock()
        tmdb.return_value.tmdb_episodes.return_value = episodes

        def recommend_name(meta, mediainfo, episodes_info=None):
            self.assertEqual(mediainfo.season, 2)
            title = next(item.name for item in episodes_info if item.episode_number == meta.begin_episode)
            return f"示例动画/Season 2/示例动画 S02E{meta.begin_episode:02d} {title}.mkv"

        host = {
            "app.modules.filemanager": SimpleNamespace(FileManagerModule=SimpleNamespace(recommend_name=recommend_name)),
            "app.chain.tmdb": SimpleNamespace(TmdbChain=tmdb),
        }
        files = [("1", "10", "Example.S02E09.mkv"), ("2", "10", "Example.S02E09.zh.srt"),
                 ("3", "10", "Example.S02E10.mkv")]
        with patch.dict(sys.modules, host), patch.object(module, "recognize_media", return_value=recognized), patch(
            "app.core.metainfo.MetaInfo", side_effect=lambda *args, **kwargs: SimpleNamespace(name="示例动画", year=2024),
        ):
            actions = module.build_plan(files, "/Library", media)
        self.assertEqual([action[3] for action in actions], ["示例动画 S02E09 真正的第九集标题.mkv",
                         "示例动画 S02E09 真正的第九集标题.zh.srt", "示例动画 S02E10 另一集标题.mkv"])
        self.assertEqual(recognized.season, 1)
        tmdb.return_value.tmdb_episodes.assert_called_once_with(tmdbid=123, season=2, episode_group="episode-group")

    def test_refresh_backfills_only_confirmed_videos_and_can_replay(self):
        from sqlalchemy import Boolean, Column, Integer, String, create_engine
        from sqlalchemy.orm import declarative_base, sessionmaker

        base = declarative_base()

        class TransferHistory(base):
            __tablename__ = "transferhistory"
            id = Column(Integer, primary_key=True)
            src = Column(String)
            dest = Column(String)
            episodes = Column(String)
            title = Column(String)
            status = Column(Boolean)

        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        plugin = self.plugin
        queue = plugin.queue
        queue.submit(magnet("B"))
        row = queue.history.list_all()[0]
        row.update(status="completed", targets=[{"media": {"title": "梦想协奏曲", "type": "电视剧"}, "episodes": [1, 2], "applied": True}],
                   organize={"state": "error", "placed": 1, "actions": [
                       ["11", "9", "/Library", "梦想协奏曲 S03E01.mkv"],
                       ["12", "9", "/Library", "梦想协奏曲 S03E01.zh.srt"],
                       ["13", "9", "/Library", "梦想协奏曲 S03E02.mkv"]]})
        queue.history.put_record(row)
        with patch.dict(sys.modules, {"app.db.models.transferhistory": SimpleNamespace(TransferHistory=TransferHistory)}), patch(
                "app.db.SessionFactory", sessions):
            plugin.refresh()
            with sessions() as db:
                self.assertEqual(db.query(TransferHistory).one().episodes, "E01")
            row["organize"].update(state="done")
            queue.history.put_record(row)
            plugin.refresh()
            plugin.refresh()
            with sessions() as db:
                entries = db.query(TransferHistory).order_by(TransferHistory.id).all()
                self.assertEqual([(e.title, e.episodes, e.status) for e in entries],
                                 [("梦想协奏曲", "E01", True), ("梦想协奏曲", "E02", True)])
        self.drive.place_item.assert_not_called()
        self.drive.get_offline_task_list_snapshot.assert_not_called()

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

    def test_empty_task_directories_only_and_bottom_up(self):
        service = self.mod("drive.p115.files").P115FileService(self.drive)
        def folder(cid):
            return {"id": cid, "name": cid, "is_dir": True}

        tree = {"9": [folder("11"), folder("88")], "11": [folder("12"), folder("15"), folder("16")],
                "12": [folder("13")], "13": [], "15": [{"id": "20", "name": "notes.txt"}], "16": []}
        deleted = []
        def recycle(func, cid, **kwargs):
            self.assertEqual(func, self.drive.client.fs_delete)
            self.assertEqual(tree[str(cid)], [])
            deleted.append(str(cid))
            for rows in tree.values():
                rows[:] = [r for r in rows if r["id"] != str(cid)]
            return {"state": True}

        self.drive._ios_request_kwargs.return_value = {}
        self.drive._rate_limited_call.side_effect = recycle
        task = {"parent_id": "9", "file_id": "11"}
        with patch.object(type(service), "get_pid_by_path", return_value=9), patch.object(
                type(service), "list_files_by_cid_checked", side_effect=lambda cid: (True, tree[cid].copy())):
            self.assertEqual(service.clean_task_directories(task, "/downloads", ["/downloads/11/16"]), 2)
            self.assertEqual(deleted, ["13", "12"])
            self.assertEqual(service.clean_task_directories(task, "/downloads", ["/downloads/11/16"]), 0)
            tree["11"].clear()
            self.assertEqual(service.clean_task_directories(task, "/downloads", []), 1)
            self.assertEqual(service.clean_task_directories(task, "/downloads", []), 0)
            self.assertEqual(deleted, ["13", "12", "11"])

    def test_directory_read_error_never_deletes(self):
        service = self.mod("drive.p115.files").P115FileService(self.drive)
        with patch.object(type(service), "get_pid_by_path", return_value=9), patch.object(
                type(service), "list_files_by_cid_checked", side_effect=[
                    (True, [{"id": "11", "name": "Pack", "is_dir": True}]), (False, [])]):
            with self.assertRaisesRegex(RuntimeError, "检查目录"):
                service.clean_task_directories({"parent_id": "9", "file_id": "11"}, "/downloads", [])
        self.drive._rate_limited_call.assert_not_called()

    def test_file_added_during_cleanup_is_retained(self):
        service = self.mod("drive.p115.files").P115FileService(self.drive)
        parent = [{"id": "11", "name": "Pack", "is_dir": True}]
        with patch.object(type(service), "get_pid_by_path", return_value=9), patch.object(
                type(service), "list_files_by_cid_checked", side_effect=[
                    (True, parent), (True, []), (True, parent), (True, [{"id": "12", "name": "new.txt"}])]):
            self.assertEqual(service.clean_task_directories({"parent_id": "9", "file_id": "11"}, "/downloads", []), 0)
        self.drive._rate_limited_call.assert_not_called()

    def test_old_done_job_can_retry_cleanup_without_moving_files(self):
        plugin = self.plugin
        plugin.queue.submit(magnet("C"))
        row = plugin.queue.history.list_all()[0]
        row.update(status="completed", organize={"state": "done", "root": "/Library",
                                                "task": {"file_id": "11", "parent_id": "9"}})
        plugin.queue.history.put_record(row)
        self.drive.clean_task_directories.side_effect = [RuntimeError("115 超时"), 1]
        self.assertTrue(plugin.history()["data"][0]["can_clean"])
        self.assertFalse(plugin.clean_history(row)["success"])
        self.assertTrue(plugin.history()["data"][0]["can_clean"])
        self.assertTrue(plugin.clean_history(row)["success"])
        self.assertFalse(plugin.history()["data"][0]["can_clean"])
        self.drive.place_item.assert_not_called()
