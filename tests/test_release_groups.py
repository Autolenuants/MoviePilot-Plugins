from offline_fixture import PluginCase, magnet


class ReleaseGroups(PluginCase):
    def test_manual_and_automatic_rules_across_sources(self):
        rules = self.mod("search.subs_filter")
        groups = dict((row["title"], row["value"]) for row in rules.FANSUB_PRESETS)
        for key in ("mikan", "animegarden", "anibt"):
            for name in ("7³ACG", "7^3ACG", "Beatrice-Raws", "Kawaiika-Raws", "Moozzi2", "ReinForce"):
                self.assertGreater(rules.fansub_priority(f"[字幕组&{name}] Example Show [简中内嵌]", prefix=key), 50)
            self.assertIsNone(rules.fansub_priority("[Beatrice-Raws] Example Show [生肉][CHS 内封]", prefix=key))
            config = {key + "_fansub_order": [groups["Moozzi2"], r"\bANI\b|ANi"]}
            priority = lambda title: rules.fansub_priority(title + " [CHS 内封]", config=config, prefix=key)
            self.assertGreater(priority("[Moozzi2] Example Show"), priority("[LoliHouse] Example Show"))
            self.assertGreater(priority("[ANI] Example Show"), priority("[Unknown] Example Animation"))
            self.assertLess(priority("[Unknown] Example Animation"), priority("[VCB-Studio] Example Show"))
            row = {"title": "[7³ACG] Example Show [无字幕]"}
            self.assertEqual(rules.filter_fansubs([row], prefix=key), [])
            self.assertEqual(rules.filter_fansubs([row], prefix=key, strict=False), [])

    def test_blocked_groups_and_subtitle_modes(self):
        rules = self.mod("search.subs_filter")
        for strict in (False, True):
            for group in ("DBD RAW", "DBD-Raws", "DBD制作组", "极影", "極影", "JYFanSub", "KTXP"):
                row = {"title": "[Sakurato] 示例 [简中内封]", "fansub": group}
                self.assertEqual(rules.filter_fansubs([row], strict=strict, fansub_order=[group]), [])
            for tag in ("简中外挂", "CHS", "生肉", "CHS 内封 外挂", "内封 ENG"):
                self.assertEqual(rules.filter_fansubs([{"title": f"[ANI] 示例 [{tag}]"}], strict=strict), [])
        client = self.mod("search.anibt.client").AniBTClient
        for mode, expected in (("EXTERNAL", False), ("EMBEDDED", True), ("NONE", False)):
            marker = client.subtitle_marker({"subtitle": mode, "language": ["CHS"]})
            self.assertEqual(bool(rules.filter_fansubs([{"title": "[ANI] 示例", "filter_title": "[ANI] 示例" + marker}])), expected)

    def test_shared_editor_lists_and_platform_order(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        settings = self.mod("core.config")
        rules = self.mod("search.subs_filter")
        config = settings.clean_config({"search_source_order": ["anibt", "mikan"],
                                        "anibt_fansub_order": [{"title": "新组", "value": "NewSub"}],
                                        "mikan_fansub_order": ["LoliHouse", "NewSub"],
                                        "anibt_exclude_re": "first", "mikan_exclude_re": "second"})
        self.assertEqual(config["fansub_order"], ["NewSub", "LoliHouse"])
        self.assertEqual(config["exclude_re"], "first")
        self.assertEqual(config["custom_groups"], [{"title": "新组", "value": "NewSub"}])
        config["fansub_block"] = ["LoliHouse"]
        config = settings.clean_config(config)
        self.assertEqual(settings.clean_config(config), config)
        for source in settings.SOURCES:
            score = lambda group: rules.fansub_priority(f"[{group}] Show [简中内封]", config=config, prefix=source)
            self.assertIsNone(score("NewSub & LoliHouse"))
            self.assertGreater(score("NewSub"), score("VCB-Studio"))
            self.assertEqual(score("VCB-Studio"), score("Unknown"))
            self.assertIsNotNone(score("DBD-Raws"))
        self.assertFalse(self.plugin.save_settings({"custom_groups": [{"title": "不合法", "value": "("}]})["success"])
        sync = self.plugin.sync
        sync.config["search_source_order"] = ["anibt", "mikan"]
        providers = {}
        for key in sync.config["search_source_order"]:
            providers[key] = MagicMock()
            providers[key].search.return_value = [{"source": key, "url": magnet("A"), "episodes": [1]}]
        sync.registry = MagicMock()
        sync.registry.get.side_effect = providers.get
        query = SimpleNamespace(subscribe=None)
        self.assertEqual(sync.search(query)[0]["source"], "anibt")
        sync.config["search_source_order"].reverse()
        self.assertEqual(sync.search(query)[0]["source"], "mikan")

    def test_rss_skips_http_attachment_without_btih(self):
        client = self.mod("search.mikan.client").MikanClient()
        rss = "<rss><channel><item><title>Example</title><enclosure url='https://example.org/a.torrent'/>{}</item></channel></rss>"
        self.assertEqual(client.parse_rss(rss.format("")), [])
        result = client.parse_rss(rss.format("<guid>" + magnet("A") + "</guid>"))
        self.assertEqual(self.mod("search.btih").magnet_hash(result[0]["url"]), "A" * 40)
