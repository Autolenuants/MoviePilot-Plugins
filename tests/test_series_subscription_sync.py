from unittest.mock import MagicMock

from offline_fixture import PluginCase, magnet


class SeriesSubscriptionSync(PluginCase):
    def test_shared_download_applies_each_subscription_once(self):
        queue = self.plugin.queue
        queue.advance = MagicMock(return_value=True)
        targets = [{"identity": [sid, "电视剧", "themoviedb:123", 1], "episodes": [3]} for sid in (1, 2)]
        for target in targets:
            self.assertTrue(queue.submit(magnet("A"), "Example", target)["success"])
        self.drive.add_offline_download.assert_called_once()
        self.state("A" * 40, "completed")
        queue.refresh()
        queue.refresh()
        self.assertEqual([call.args[0]["identity"][0] for call in queue.advance.call_args_list], [1, 2])
