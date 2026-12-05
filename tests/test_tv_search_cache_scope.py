from offline_fixture import PluginCase, MediaType, magnet


class TVSearchCacheScope(PluginCase):
    def test_cached_search_still_filters_the_requested_season_and_series(self):
        self.candidates([{"url": magnet("A"), "title": "[ANI] Example Show S01 - 03 [CHS 内封]"},
                         {"url": magnet("B"), "title": "[ANI] Example Show S02 - 03 [CHS 内封]"},
                         {"url": magnet("C"), "title": "[ANI] Other Show S02 - 03 [CHS 内封]"}])
        for title, season, letter in [("Example Show", 1, "A"), ("Example Show", 2, "B"), ("Other Show", 2, "C")]:
            result = self.plugin.search_resources({"keyword": title, "season": season})
            self.assertEqual([row["url"] for row in result["data"]], [magnet(letter)])
