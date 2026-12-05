from offline_fixture import PluginCase, magnet, release


class MovieOfflineSync(PluginCase):
    def test_movie_skips_season_and_episodic_release(self):
        self.subscribe(movie=True)
        rows = [release("A", "LoliHouse", 3),
                {"url": magnet("B"), "title": "[LoliHouse] Example Show S01 [CHS 内封]"},
                {"url": magnet("C"), "title": "[VCB-Studio] Example Show [1080p][CHS 内封]"}]
        self.candidates(rows)
        self.assertTrue(self.plugin.run_sync()["success"])
        self.drive.add_offline_download.assert_called_once_with(magnet("C"), "/Anime")
        self.oper.update.assert_not_called()
        self.state("C" * 40, "completed")
        self.plugin.refresh()
        self.oper.update.assert_called_once_with(3, {"note": [1], "lack_episode": 0})

    def test_subscription_uses_matching_episode_then_release_group(self):
        sub = self.subscribe()
        rows = [release("A", "LoliHouse", 3, "https://115.com/s/legacy"),
                release("B", "LoliHouse", 4), release("C", "Beatrice-Raws", 3),
                release("D", "UnknownTeam", 3)]
        self.candidates(rows)
        self.assertTrue(self.plugin.run_sync()["success"])
        self.drive.add_offline_download.assert_called_once_with(magnet("C"), "/Anime")
        self.plugin.run_sync()
        self.assertEqual(self.drive.add_offline_download.call_count, 1)
        self.oper.update.assert_not_called()
        self.plugin.init_plugin()
        self.plugin.queue.drive = self.drive
        self.state("C" * 40, "completed")
        self.plugin.refresh()
        self.plugin.refresh()
        self.assertEqual(sub.note, [1, 2, 3, 4])
        self.oper.update.assert_called_once_with(3, {"note": [1, 2, 3, 4], "lack_episode": 0})

    def test_unknown_group_fallback_and_failed_download(self):
        self.subscribe()
        self.candidates([release("A", "UnknownTeam", 3), release("B", "Beatrice-Raws", 4)])
        self.plugin.run_sync()
        self.drive.add_offline_download.assert_called_once_with(magnet("A"), "/Anime")
        self.state("A" * 40, "failed")
        self.plugin.refresh()
        self.oper.update.assert_not_called()

    def test_pack_only_applies_missing_episodes_to_verified_subscription(self):
        sub = self.subscribe()
        sub.note = [1]
        self.candidates([{"url": magnet("A"), "title": "[VCB-Studio] Example Show [01-03][1080p][CHS 内封]"}])
        self.plugin.run_sync()
        self.assertEqual(self.plugin.history()["data"][0]["episodes"], [2, 3])
        sub.season = 2
        self.state("A" * 40, "completed")
        self.plugin.refresh()
        self.oper.update.assert_not_called()
