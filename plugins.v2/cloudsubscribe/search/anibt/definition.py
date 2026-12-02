"""AniBT 搜索渠道自描述规范与表单声明。"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from .client import AniBTClient
from .provider import create_anibt_provider
from .service import AniBTSearchService
from ..mikan.definition import FANSUB_PRESETS
from ..subs_filter import (
    DEFAULT_ANIME_EXCLUDE_RE,
    DEFAULT_CHINESE_RE,
    DEFAULT_FANSUB_ORDER,
    DEFAULT_NO_SUBS_RE,
)
from ...core.definitions import FieldSpec, GroupSpec, SearchSourceDefinition


class AniBTSourceDefinition(SearchSourceDefinition):
    """AniBT 搜索渠道规范。

    AniBT 以 bgm.tv 番剧条目组织资源，字幕信息（CHS/CHT/EXTERNAL/EMBEDDED）
    由接口直接给出，因此中文字幕判定优先使用结构化字段，标题正则仅作兜底。
    """

    id = "anibt"
    name = "AniBT"
    icon = "mdi-television-classic"
    color = "cyan-darken-2"
    order = 80

    @classmethod
    def configure_owner(cls, owner: Any, config: Mapping[str, Any]) -> None:
        value = lambda key, default=None: cls.config_value(owner.__dict__, key, default)
        owner._anibt_base_url = str(
            value("anibt_base_url", "https://anibt.net") or "https://anibt.net"
        ).strip()
        owner._anibt_result_limit = max(1, min(int(value("anibt_result_limit", 50) or 50), 200))
        owner._anibt_request_interval = max(
            1.0, min(float(value("anibt_request_interval", 1.5) or 1.5), 10.0)
        )
        owner._anibt_timeout = max(5, min(int(value("anibt_timeout", 60) or 60), 120))
        owner._anibt_fansub_order = list(value("anibt_fansub_order", []) or [])
        owner._anibt_exclude_re = str(value("anibt_exclude_re", "") or "").strip()
        owner._anibt_no_subs_re = str(value("anibt_no_subs_re", "") or "").strip()
        owner._anibt_chinese_re = str(value("anibt_chinese_re", "") or "").strip()

    @classmethod
    def get_config_groups(cls, context: Optional[Dict[str, Any]] = None) -> List[GroupSpec]:
        return [
            GroupSpec(
                tab="anibt",
                title="AniBT",
                icon="mdi-television-classic",
                fields=[
                    FieldSpec(
                        key="anibt_base_url",
                        label="站点地址",
                        placeholder="https://anibt.net",
                        default="https://anibt.net",
                        cols=12,
                        extra={
                            "hint": "使用官方 Open API（/api/bgm/search 与 /api/anime/groups），无需登录或 API Key"
                        },
                    ),
                    FieldSpec(
                        key="anibt_fansub_order",
                        label="字幕组优先级偏好",
                        type="priority-order",
                        default=list(DEFAULT_FANSUB_ORDER[:5]),
                        cols=12,
                        options=FANSUB_PRESETS,
                        extra={"allowCustom": True},
                    ),
                    FieldSpec(
                        key="anibt_exclude_re",
                        label="动漫排除正则",
                        type="text",
                        default=DEFAULT_ANIME_EXCLUDE_RE,
                        cols=12,
                    ),
                    FieldSpec(
                        key="anibt_no_subs_re",
                        label="生肉/无字幕排除正则",
                        type="text",
                        default=DEFAULT_NO_SUBS_RE,
                        cols=12,
                    ),
                    FieldSpec(
                        key="anibt_chinese_re",
                        label="中文字幕匹配正则",
                        type="text",
                        default=DEFAULT_CHINESE_RE,
                        cols=12,
                        extra={
                            "hint": "AniBT 返回结构化字幕标记（简繁/简体/繁体/生肉），正则仅用于兜底"
                        },
                    ),
                    FieldSpec(
                        key="test_anibt",
                        label="测试搜索",
                        type="test-source",
                        source="anibt",
                        cols=12,
                    ),
                ],
            ),
            GroupSpec(
                tab="anibt",
                title="搜索与限速",
                icon="mdi-shield-search",
                fields=[
                    FieldSpec(
                        key="anibt_result_limit",
                        label="候选上限",
                        type="number",
                        default=50,
                        min=1,
                        max=200,
                        cols=4,
                    ),
                    FieldSpec(
                        key="anibt_request_interval",
                        label="请求间隔",
                        type="number",
                        default=1.5,
                        min=1.0,
                        max=10,
                        step=0.1,
                        suffix="秒",
                        cols=4,
                        extra={"hint": "站点限制约 30~60 次/分钟/IP，建议不低于 1.5 秒"},
                    ),
                    FieldSpec(
                        key="anibt_timeout",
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
            cls.config_value(config, "anibt_base_url", "https://anibt.net") or "https://anibt.net"
        ).strip()
        return AniBTClient(
            base_url=base_url,
            timeout=int(cls.config_value(config, "anibt_timeout", 60) or 60),
            interval=float(cls.config_value(config, "anibt_request_interval", 1.5) or 1.5),
            proxy=ctx.get("proxy"),
        )

    @classmethod
    def create_service(
            cls, client: Any, config: Dict[str, Any], context: Optional[Any] = None
    ) -> Any:
        if not client:
            return None
        return AniBTSearchService(
            client,
            result_limit=int(cls.config_value(config, "anibt_result_limit", 50) or 50),
            config=dict(config or {}),
        )

    @classmethod
    def create_provider(
            cls, service: Any, client: Any, config: Dict[str, Any], context: Optional[Any] = None
    ) -> Any:
        if not client or not service:
            return None
        limit = int(cls.config_value(config, "anibt_result_limit", 50) or 50)
        return create_anibt_provider(
            service,
            {"base_url": client.base_url, "limit": limit},
        )
