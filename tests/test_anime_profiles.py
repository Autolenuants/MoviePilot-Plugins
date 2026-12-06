from types import SimpleNamespace
from unittest.mock import patch

from offline_fixture import PluginCase, magnet, release


class AnimeProfiles(PluginCase):
    def test_non_japanese_animation_enters_subscription_search(self):
        sub = self.subscribe()
        sub.media_category = "国产剧"
        sub.note = [1, 2]
        mod = self.mod("core.subscription_sync")
        media = SimpleNamespace(type=mod.MediaType.TV, original_language="zh", genre_ids=[18])
        with patch.object(mod, "subscription_media", return_value=media), patch.object(
            self.plugin.sync, "search", return_value=[]
        ) as search:
            self.assertTrue(self.plugin.run_sync()["success"])
            search.assert_not_called()
            media.genre_ids = [16]
            self.assertTrue(self.plugin.run_sync()["success"])
            search.assert_called_once()
            self.assertEqual(search.call_args.args[0].target_episodes, (3, 4))

    def test_airing_locks_first_accepted_group_across_restart(self):
        sub = self.subscribe()
        sub.note = [1, 2]
        self.candidates([release("A", "LoliHouse", 3), release("B", "SweetSub", 4)])
        self.assertTrue(self.plugin.run_sync()["success"])
        self.drive.add_offline_download.assert_called_once_with(magnet("A"), "/Anime")
        self.plugin.init_plugin()
        self.plugin.queue.drive = self.drive
        self.candidates([release("B", "SweetSub", 4), release("C", "LoliHouse", 4)])
        self.assertTrue(self.plugin.run_sync()["success"])
        self.assertEqual(self.drive.add_offline_download.call_count, 2)
        self.drive.add_offline_download.assert_called_with(magnet("C"), "/Anime")

    def test_airing_without_total_waits_for_locked_group(self):
        sub = self.subscribe()
        sub.total_episode = 0
        sub.lack_episode = 0
        sub.note = [1, 2]
        self.candidates([release("A", "SweetSub", 3), release("B", "UnknownTeam", 4)])
        self.plugin.run_sync()
        self.drive.add_offline_download.assert_called_once_with(magnet("A"), "/Anime")
        self.state("A" * 40, "completed")
        self.plugin.refresh()
        self.oper.update.assert_called_once_with(3, {"note": [1, 2, 3]})
        self.candidates([release("B", "UnknownTeam", 4)])
        self.plugin.run_sync()
        self.drive.add_offline_download.assert_called_once()

    def test_finished_accepts_only_full_pack_with_its_own_rules_and_paths(self):
        self.subscribe()
        profiles = self.plugin.get_config()["profiles"]
        profiles["finished"].update(p115_transfer_path="/下载/完结", p115_media_path="/库/完结",
                                    fansub_block=["LoliHouse"])
        profiles["movie"]["p115_media_path"] = "/库/剧场版"
        self.assertTrue(self.plugin.save_settings({"profiles": profiles, "finished_subscription_ids": [3],
                        "p115_media_path": "/库/新番", "organize_after_transfer": True})["success"])
        self.plugin.queue.drive = self.drive
        rows = [release("A", "SweetSub", 3)]
        for letter, group, end in (("B", "SweetSub", 3), ("C", "LoliHouse", 4), ("D", "SweetSub", 4)):
            rows.append({"url": magnet(letter), "title": f"[{group}] Example Show [01-0{end}][CHS 内封]"})
        self.candidates(rows)
        self.assertTrue(self.plugin.run_sync()["success"])
        self.drive.add_offline_download.assert_called_once_with(magnet("D"), "/下载/完结")
        self.assertEqual(self.plugin.queue.history.list_all()[0]["organize"]["root"], "/库/完结")

    def test_movie_submission_and_classification(self):
        sub = self.subscribe(movie=True)
        profiles = self.plugin.get_config()["profiles"]
        profiles["movie"]["p115_transfer_path"] = "/剧场版离线"
        self.assertTrue(self.plugin.save_settings({"profiles": profiles})["success"])
        self.plugin.queue.drive = self.drive
        self.candidates([{"url": magnet("C"), "title": "[SweetSub] Example Show [CHS 内封]"}])
        self.plugin.run_sync()
        self.drive.add_offline_download.assert_called_once_with(magnet("C"), "/剧场版离线")
        mod = self.mod("core.subscription_sync")
        media = SimpleNamespace(type=mod.MediaType.TV, status="Returning Series",
                                tmdb_info={"last_episode_to_air": {"season_number": 3}})
        sub.season = 2
        self.assertEqual(mod.season_profile(media, sub, self.plugin.get_config()), "finished")
        sub.season = 3
        self.assertEqual(mod.season_profile(media, sub, self.plugin.get_config()), "airing")
