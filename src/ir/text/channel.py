"""原站频道归一化与社会类频道直通判定。

规则：仅当原站栏目名明确属于社会 / 民生 / 法治 / 城事等社会类频道时，
才标记为 ``is_social = 1``；综合、要闻等频道一律不补充社会分类。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SOCIAL_KEYWORDS = (
    "社会",
    "民生",
    "法治",
    "法制",
    "城事",
    "都市",
    "身边",
    "百姓",
    "公共安全",
    "教育",
    "健康",
    "医疗",
    "拍案",
    "世相",
)

_CATEGORY_RULES: list[tuple[tuple[str, ...], str]] = [
    (("社会", "民生", "法治", "法制", "城事", "都市", "身边", "百姓", "公共安全", "教育", "健康", "医疗", "拍案", "世相"), "社会"),
    (("国内", "要闻", "时政", "中国"), "国内"),
    (("国际", "环球", "世界", "外事", "军事"), "国际"),
    (("财经", "经济", "金融", "股票", "证券", "股市", "理财", "商业", "汽车", "房产"), "财经"),
    (("科技", "数码", "互联网", "科学", "it", "通信"), "科技"),
    (("文娱", "娱乐", "文化", "影视", "明星", "艺术"), "文娱"),
    (("体育", "足球", "篮球", "奥运", "赛事"), "体育"),
]

_SANITIZE_RE = re.compile(r"[\s/|>»\-]+")


@dataclass(frozen=True)
class ChannelInfo:
    category: str
    is_social: bool


def _normalize_channel_name(raw_channel: str | None) -> str:
    if not raw_channel:
        return ""
    name = raw_channel.strip().lower()
    name = _SANITIZE_RE.sub("", name)
    return name


def classify_channel(raw_channel: str | None) -> ChannelInfo:
    """将原站栏目名映射为归一化分类，并判断是否社会类直通。"""

    name = _normalize_channel_name(raw_channel)
    if not name:
        return ChannelInfo(category="综合", is_social=False)

    is_social = any(k in name for k in SOCIAL_KEYWORDS)
    for keywords, category in _CATEGORY_RULES:
        if any(k in name for k in keywords):
            return ChannelInfo(category=category, is_social=is_social)
    return ChannelInfo(category="综合", is_social=False)


CATEGORY_NAMES = ("社会", "国内", "国际", "财经", "科技", "文娱", "体育", "综合")
SOURCE_NAMES = {
    "chinanews": "中新网",
    "thepaper": "澎湃新闻",
    "sina": "新浪新闻",
    "cctv": "央视网",
    "netease": "网易新闻",
}
SOURCE_BASE_URLS = {
    "chinanews": "https://www.chinanews.com.cn",
    "thepaper": "https://www.thepaper.cn",
    "sina": "https://news.sina.com.cn",
    "cctv": "https://news.cctv.com",
    "netease": "https://news.163.com",
}
