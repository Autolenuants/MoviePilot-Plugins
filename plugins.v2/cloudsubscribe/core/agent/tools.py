"""MoviePilot 智能体的动漫检索与 115 磁力提交入口。"""

import json
from typing import Literal, Type

from app.agent.tools.base import MoviePilotTool
from app.agent.tools.tags import ToolTag
from app.core.plugin import PluginManager
from pydantic import BaseModel, Field


class SearchInput(BaseModel):
    keyword: str = Field(description="动漫作品名")
    season: int = Field(default=1, ge=0, description="季号")
    profile: Literal["airing", "finished", "movie"] = Field(default="airing", description="新番、完结或剧场版规则")
    media_type: str = Field(default="tv", description="tv 或 movie")


class MagnetInput(BaseModel):
    profile: Literal["airing", "finished", "movie"] = Field(default="airing", description="所选搜索结果的 profile")
    url: str = Field(description="所选资源的完整磁力链接")


class ResourceSearchTool(MoviePilotTool):
    name: str = "cloudsubscribe_resource_search"
    tags: list[str] = [ToolTag.Read, ToolTag.Plugin]
    description: str = "按作品和季号搜索动漫磁力候选，返回可供选择的磁力链接。"
    args_schema: Type[BaseModel] = SearchInput

    def get_tool_message(self, **kwargs):
        return "正在搜索动漫磁力"

    async def run(self, keyword: str, season: int = 1, media_type: str = "tv", profile: str = "airing", **kwargs):
        plugin = PluginManager().running_plugins.get("CloudSubscribe")
        if not plugin or not plugin.get_state() or not plugin.get_config()["agent_enabled"]:
            return "插件工具已关闭"
        result = await self.run_blocking("default", plugin.search_resources,
                                         {"keyword": keyword, "season": season, "media_type": media_type, "profile": profile})
        return json.dumps(result, ensure_ascii=False)


class MagnetTool(MoviePilotTool):
    name: str = "cloudsubscribe_resource_select"
    tags: list[str] = [ToolTag.Write, ToolTag.Plugin]
    description: str = "用户要求下载选中资源时，将其磁力提交到配置的 115 离线目录。"
    args_schema: Type[BaseModel] = MagnetInput

    def get_tool_message(self, **kwargs):
        return "正在提交到 115"

    async def run(self, url: str, profile: str = "airing", **kwargs):
        plugin = PluginManager().running_plugins.get("CloudSubscribe")
        if not plugin or not plugin.get_state() or not plugin.get_config()["agent_enabled"]:
            return "插件工具已关闭"
        result = await self.run_blocking("default", plugin.submit, {"url": url, "profile": profile})
        return result["message"]
