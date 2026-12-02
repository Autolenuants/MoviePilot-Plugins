"""AnimeGarden 搜索渠道自描述规范与表单声明。"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from .client import AnimeGardenClient
from .provider import create_animegarden_provider
from .service import AnimeGardenSearchService
from ..mikan.definition import FANSUB_PRESETS
from ..subs_filter import (
    DEFAULT_ANIME_EXCLUDE_RE,
    DEFAULT_CHINESE_RE,
    DEFAULT_FANSUB_ORDER,
    DEFAULT_NO_SUBS_RE,
)
from ...core.definitions import FieldSpec, GroupSpec, SearchSourceDefinition


class AnimeGardenSourceDefinition(SearchSourceDefinition):
    """AnimeGarden 搜索渠道规范。"""

    id = "animegarden"
    name = "AnimeGarden"
    icon = "mdi-flower-tulip-outline"
    color = "deep-orange-darken-1"
    order = 70

    @classmethod
    def configure_owner(cls, owner: Any, config: Mapping[str, Any]) -> None:
        value = lambda key, default=None: cls.config_value(owner.__dict__, key, default)
        owner._animegarden_base_url = str(
            value("animegarden_base_url", "https://api.animes.garden")
            or "https://api.animes.garden"
        ).strip()
        owner._animegarden_result_limit = max(
            1, min(int(value("animegarden_result_limit", 50) or 50), 200)
        )
        owner._animegarden_request_interval = max(
            0.5, min(float(value("animegarden_request_interval", 1.0) or 1.0), 10.0)
        )
        owner._animegarden_timeout = max(5, min(int(value("animegarden_timeout", 60) or 60), 120))
        owner._animegarden_fansub_order = list(value("animegarden_fansub_order", []) or [])
        owner._animegarden_exclude_re = str(value("animegarden_exclude_re", "") or "").strip()
        owner._animegarden_no_subs_re = str(value("animegarden_no_subs_re", "") or "").strip()
        owner._animegarden_chinese_re = str(value("animegarden_chinese_re", "") or "").strip()

    @classmethod
    def get_config_groups(cls, context: Optional[Dict[str, Any]] = None) -> List[GroupSpec]:
        return [
            GroupSpec(
                tab="animegarden",
                title="AnimeGarden",
                icon="mdi-flower-tulip-outline",
                fields=[
                    FieldSpec(
                        key="animegarden_base_url",
                        label="接口地址",
                        placeholder="https://api.animes.garden",
                        default="https://api.animes.garden",
                        cols=12,
                    ),
                    FieldSpec(
                        key="animegarden_fansub_order",
                        label="字幕组优先级偏好",
                        type="priority-order",
                        default=list(DEFAULT_FANSUB_ORDER[:5]),
                        cols=12,
                        options=FANSUB_PRESETS,
                        extra={"allowCustom": True},
                    ),
                    FieldSpec(
                        key="animegarden_exclude_re",
                        label="动漫排除正则",
                        type="text",
                        default=DEFAULT_ANIME_EXCLUDE_RE,
                        cols=12,
                    ),
                    FieldSpec(
                        key="animegarden_no_subs_re",
                        label="生肉/无字幕排除正则",
                        type="text",
                        default=DEFAULT_NO_SUBS_RE,
                        cols=12,
                    ),
                    FieldSpec(
                        key="animegarden_chinese_re",
                        label="中文字幕匹配正则",
                        type="text",
                        default=DEFAULT_CHINESE_RE,
                        cols=12,
                    ),
                    FieldSpec(
                        key="test_animegarden",
                        label="测试搜索",
                        type="test-source",
                        source="animegarden",
                        cols=12,
                    ),
                ],
            ),
            GroupSpec(
                tab="animegarden",
                title="搜索与限速",
                icon="mdi-shield-search",
                fields=[
                    FieldSpec(
                        key="animegarden_result_limit",
                        label="候选上限",
                        type="number",
                        default=50,
                        min=1,
                        max=200,
                        cols=4,
                    ),
                    FieldSpec(
                        key="animegarden_request_interval",
                        label="请求间隔",
                        type="number",
                        default=1.0,
                        min=0.5,
                        max=10,
                        step=0.1,
                        suffix="秒",
                        cols=4,
                    ),
                    FieldSpec(
                        key="animegarden_timeout",
                        label="搜索超时",
                        type="number",
                        default=60,
                        min=5,
                        max=120,
                        suffix="秒",
                        cols=4,
                    ),
                ],
            ),
        ]

    @classmethod
    def create_client(cls, config: Dict[str, Any], context: Optional[Any] = None) -> Any:
        ctx = context or {}
        base_url = str(
            cls.config_value(config, "animegarden_base_url", "https://api.animes.garden")
            or "https://api.animes.garden"
        ).strip()
        return AnimeGardenClient(
            base_url=base_url,
            timeout=int(cls.config_value(config, "animegarden_timeout", 60) or 60),
            interval=float(cls.config_value(config, "animegarden_request_interval", 1.0) or 1.0),
            proxy=ctx.get("proxy"),
        )

    @classmethod
    def create_service(
            cls, client: Any, config: Dict[str, Any], context: Optional[Any] = None
    ) -> Any:
        if not client:
            return None
        return AnimeGardenSearchService(
            client,
            result_limit=int(cls.config_value(config, "animegarden_result_limit", 50) or 50),
            config=dict(config or {}),
        )

    @classmethod
    def create_provider(
            cls, service: Any, client: Any, config: Dict[str, Any], context: Optional[Any] = None
    ) -> Any:
        if not client or not service:
            return None
        limit = int(cls.config_value(config, "animegarden_result_limit", 50) or 50)
        return create_animegarden_provider(
            service,
            {"base_url": client.base_url, "limit": limit},
        )
