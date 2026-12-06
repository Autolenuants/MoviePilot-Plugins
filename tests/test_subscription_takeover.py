import json
from types import SimpleNamespace

from offline_fixture import MediaType, PluginCase, magnet, release


class SubscriptionTakeover(PluginCase):
    def setUp(self):
        super().setUp()
        self.sub = self.subscribe()
        self.sub.note = []
        self.plugin._applied_config["takeover_policy"] = "only"
        self.media_info = SimpleNamespace(title="Example Show", type=MediaType.TV, category="动漫", tmdb_id=123)
        self.event = SimpleNamespace(event_data=SimpleNamespace(
            origin='Subscribe|' + json.dumps({"id": 3, "tmdbid": 123, "season": 1}),
            context=SimpleNamespace(media_info=self.media_info,
                                    meta_info=SimpleNamespace(season_list=[1], episode_list=[3])),
            episodes=[3], cancel=False))
        self.candidates([])

    def dispatch(self):
        self.event.event_data.cancel = False
        self.plugin.on_resource_download(self.event)
        return self.event.event_data.cancel

    def test_only_waits_and_manual_out_of_scope_or_wrong_season_pass(self):
        self.assertTrue(self.dispatch())
        self.assertFalse(self.drive.add_offline_download.called)
        self.event.event_data.context.meta_info.season_list = [2]
        self.assertFalse(self.dispatch())
        self.event.event_data.context.meta_info.season_list = [1]
        self.media_info.tmdb_id = 999
        self.assertFalse(self.dispatch())
        self.media_info.tmdb_id = 123
        self.sub.state = "S"
        self.assertFalse(self.dispatch())
        self.sub.state = "R"
        self.event.event_data.origin = "Manual"
        self.assertFalse(self.dispatch())

    def test_fallback_single_release_and_no_duplicate_or_early_progress(self):
        self.plugin._applied_config["takeover_policy"] = "off"
        self.assertFalse(self.dispatch())
        self.plugin._applied_config["takeover_fallback_ids"] = ["3"]
        self.assertFalse(self.dispatch())
        self.candidates([release("A", "SweetSub", 3), release("B", "SweetSub", 4)])
        # Drop the previous negative raw search cache, as a later refresh would.
        self.plugin.sync.registry.require("mikan").require(self.mod("core.search").SearchCapability.RESOURCE_SEARCH).clear_cache()
        self.assertTrue(self.dispatch())
        self.assertTrue(self.dispatch())
        self.drive.add_offline_download.assert_called_once_with(magnet("A"), "/Anime")
        self.oper.update.assert_not_called()

    def test_fallback_pack_preflight_and_partial_refusal(self):
        self.plugin._applied_config["takeover_policy"] = "fallback"
        self.event.event_data.episodes = [3, 4]
        self.candidates([release("A", "SweetSub", 3)])
        self.assertFalse(self.dispatch())
        self.drive.add_offline_download.assert_not_called()
        self.plugin._applied_config["takeover_policy"] = "only"
        self.assertTrue(self.dispatch())
        self.drive.add_offline_download.assert_called_once()
        self.plugin._applied_config["takeover_policy"] = "fallback"
        self.assertTrue(self.dispatch())
        self.assertEqual(self.plugin.queue.covered([3, "电视剧", "themoviedb:123", 1], confirmed=True), {3})
        self.oper.update.assert_not_called()

    def test_rejected_movie_is_released_to_mp(self):
        self.sub = self.subscribe(movie=True)
        self.media_info.type = MediaType.MOVIE
        self.plugin._applied_config["takeover_policy"] = "fallback"
        self.candidates([{"url": magnet("C"), "title": "[SweetSub] Example Show [CHS 内封]"}])
        self.drive.add_offline_download.return_value = False
        self.assertFalse(self.dispatch())
        self.drive.add_offline_download.assert_called_once()
