"""Load the real plugin with a temporary SQLite database and a small MoviePilot host."""

import importlib.util
import logging
import sys
import tempfile
import types
import unittest
from enum import Enum
from pathlib import Path
from unittest.mock import MagicMock


class MediaType(Enum):
    MOVIE = "电影"
    TV = "电视剧"


class Cache(dict):
    def __init__(self, **kwargs):
        super().__init__()

    def set(self, key, value, **kwargs):
        self[key] = value


class PluginCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        def isolated(name):
            return name.split(".")[0] in {"app", "p115client", "test_cloudsubscribe_v2"}

        original = {key: value for key, value in sys.modules.items() if isolated(key)}

        def restore_modules():
            for key in list(sys.modules):
                if isolated(key):
                    del sys.modules[key]
            sys.modules.update(original)

        self.addCleanup(restore_modules)
        self.oper = MagicMock()
        self.media = types.SimpleNamespace
        self.events = types.SimpleNamespace(register=lambda name: lambda func: func)
        packages = {}

        def mock_module(name, **attrs):
            if name not in packages:
                module = types.ModuleType(name)
                module.__path__ = []
                packages[name] = sys.modules[name] = module
                if "." in name:
                    parent, attr = name.rsplit(".", 1)
                    setattr(mock_module(parent), attr, module)
            module = packages[name]
            vars(module).update(attrs)
            return module

        mock_module("app.log", logger=logging.getLogger("cloudsubscribe.tests"))
        mock_module("app.schemas.types", MediaType=MediaType, SystemConfigKey=MagicMock(),
                    ChainEventType=types.SimpleNamespace(ResourceDownload=2), EventType=types.SimpleNamespace(SubscribeAdded=1), NotificationType=MagicMock())
        mock_module("app.schemas", MediaInfo=self.media, TorrentInfo=types.SimpleNamespace)
        mock_module("app.core.context", MediaInfo=self.media)
        mock_module("app.core.metainfo", MetaInfo=MagicMock())
        mock_module("app.core.event", Event=object, eventmanager=self.events)
        mock_module("app.core.cache", TTLCache=Cache)
        mock_module("app.core.config", settings=types.SimpleNamespace(TZ="UTC", DB_TIMEOUT=5))
        self.host_config = MagicMock(return_value=None)
        mock_module("app.plugins", _PluginBase=type("PluginBase", (), {"get_config": self.host_config}))
        mock_module("app.chain.media", MediaChain=MagicMock())
        mock_module("app.chain.subscribe", SubscribeChain=type("Chain", (), {"finish_subscribe_or_not": MagicMock()}))
        mock_module("app.chain.download", DownloadChain=MagicMock())
        mock_module("app.chain.recommend", RecommendChain=MagicMock())
        mock_module("app.chain.anilist", AniListChain=MagicMock())
        mock_module("app.helper.message", TemplateHelper=MagicMock())
        mock_module("app.db", SessionFactory=MagicMock())
        mock_module("app.db.subscribe_oper", SubscribeOper=lambda **kw: self.oper)
        mock_module("app.db.systemconfig_oper", SystemConfigOper=MagicMock())
        mock_module("app.utils.string", StringUtils=MagicMock())
        mock_module("app.utils.dom", DomUtils=MagicMock())
        # An installed SDK must never log in during a test.
        sys.modules["p115client"] = None
        for key in list(sys.modules):
            if key.startswith("test_cloudsubscribe_v2."):
                del sys.modules[key]
        root = Path(__file__).resolve().parents[1] / "plugins.v2/cloudsubscribe"
        spec = importlib.util.spec_from_file_location("test_cloudsubscribe_v2", root / "__init__.py",
                                                      submodule_search_locations=[str(root)])
        self.module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.module
        spec.loader.exec_module(self.module)
        self.plugin = self.module.CloudSubscribe()
        self.plugin.get_data_path = lambda: Path(self.tmp.name)
        self.plugin.init_plugin({"enabled": True, "cookies": "UID=123_A1; CID=test",
                                 "p115_transfer_path": "/Anime", "search_source_order": ["mikan"]})
        self.addCleanup(self.plugin.stop_service)
        self.drive = MagicMock()
        self.drive.add_offline_download.return_value = True
        self.drive.get_pid_by_path.return_value = 9
        self.drive.get_offline_task_list_snapshot.return_value = {"refresh_ok": True, "tasks": []}
        self.plugin.queue.drive = self.drive

    def mod(self, name):
        return sys.modules["test_cloudsubscribe_v2." + name]

    def subscribe(self, *, movie=False):
        sub = types.SimpleNamespace(id=3, name="Example Show", season=None if movie else 1,
                                    type=(MediaType.MOVIE if movie else MediaType.TV).value, state="R",
                                    note=[] if movie else [1, 2, 4], total_episode=1 if movie else 4,
                                    start_episode=1, lack_episode=1, year="2024", tmdbid=123,
                                    media_category="动漫", best_version=False, filter_groups=[])
        self.oper.get.return_value = sub
        self.oper.list.return_value = [sub]
        media = self.media(title=sub.name, type=MediaType(sub.type), category="动漫", year="2024")
        self.mod("core.subscription_sync").subscription_media = lambda record: media
        return sub

    def candidates(self, rows):
        provider = self.plugin.sync.registry.require("mikan")
        client = provider.require(self.mod("core.search").SearchCapability.RESOURCE_SEARCH)._client
        client.search_html = MagicMock(return_value=rows)

    def state(self, digest, state):
        self.drive.get_offline_task_list_snapshot.return_value = {
            "refresh_ok": True, "tasks": [{"id": digest, "state": state, "parent_id": "9"}]}


def magnet(letter):
    return "magnet:?xt=urn:btih:" + letter * 40


def release(letter, group, episode, url=None):
    return {"title": f"[{group}] Example Show - {episode:02d} [1080p][CHS 内封]",
            "url": magnet(letter) if url is None else url, "size": 123}
