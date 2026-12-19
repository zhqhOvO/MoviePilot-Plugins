"""
使用 MoviePilot 内置 TMDB 能力校验 AI 识别候选并解析官方片名、年份与 TMDB ID。

AI 只负责从文件名给出候选片名、年份和类型。本模块通过宿主已配置的 TMDB
模块复核候选，优先输出 TMDB 官方中文名（简体优先），只有没有中文名时才回退
英文/原名片名。最终识别要素带回真实 TMDB 数字标识，避免把拼音或猜测直接写回。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any, List, Optional, Sequence, Tuple

from .recognizer import AIRecognitionResult, normalize_year

# 常用汉字范围（含扩展 A 与兼容汉字），用于判断标题是否已有中文名。
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
# 用于标题比较的标点/空白归一化。
_TITLE_PUNCT_RE = re.compile(r"[\W_]+", re.UNICODE)
_DATE_YEAR_RE = re.compile(r"^\s*(\d{4})")

try:  # MoviePilot 已依赖 zhconv 用于 TMDB 中文标题处理，插件仅作可选复用。
    from zhconv import convert as _zhconv_convert
except Exception:  # pragma: no cover - 缺少可选库时保持 TMDB 原中文标题
    _zhconv_convert = None


class TMDBMatchError(RuntimeError):
    """表示 AI 候选无法在 MoviePilot 的 TMDB 数据中验证为可信条目。"""


def _clean_text(value: Any) -> str:
    """返回去除首尾空白的字符串，非字符串或空值返回空串。"""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split()).strip()


def _has_han(value: Any) -> bool:
    """判断标题中是否包含汉字。"""
    return bool(isinstance(value, str) and _HAN_RE.search(value))


def _simplify_chinese(value: str) -> str:
    """在可选 zhconv 可用时把中文标题转为简体；转换失败保留原文。"""
    text = _clean_text(value)
    if not text or _zhconv_convert is None:
        return text
    try:
        return _clean_text(_zhconv_convert(text, "zh-hans")) or text
    except Exception:
        return text


def _title_key(value: Any) -> str:
    """把标题归一成去空白/标点、兼容全角与小写的比较键。"""
    text = unicodedata.normalize("NFKC", _clean_text(value)).casefold()
    return _TITLE_PUNCT_RE.sub("", text)


def _type_code(value: Any, media_type_cls: Any = None) -> Optional[str]:
    """把宿主 MediaType 枚举、字符串或模型值归一为 movie 或 tv。"""
    if value is None or isinstance(value, bool):
        return None
    if media_type_cls is not None:
        movie = getattr(media_type_cls, "MOVIE", None)
        tv = getattr(media_type_cls, "TV", None)
        if movie is not None and value == movie:
            return "movie"
        if tv is not None and value == tv:
            return "tv"
    name = getattr(value, "name", None)
    if isinstance(name, str):
        upper_name = name.upper()
        if upper_name == "MOVIE":
            return "movie"
        if upper_name == "TV":
            return "tv"
    raw = getattr(value, "value", value)
    text = str(raw or "").strip().casefold()
    if text in {"movie", "film", "电影", "movie_type"}:
        return "movie"
    if text in {"tv", "series", "tv series", "show", "电视剧", "剧集"}:
        return "tv"
    return None


def _translation_entries(info: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """提取 TMDB translations 列表，兼容字典包装和裸列表。"""
    container = info.get("translations")
    if isinstance(container, Mapping):
        entries = container.get("translations")
    else:
        entries = container
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, Mapping)]


def _alternative_entries(info: Mapping[str, Any], code: str) -> List[Mapping[str, Any]]:
    """提取 TMDB alternative_titles 列表，电影与剧集的包装键不同。"""
    container = info.get("alternative_titles")
    if not isinstance(container, Mapping):
        return []
    entries = container.get("titles") if code == "movie" else container.get("results")
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, Mapping)]


def _translation_title(entry: Mapping[str, Any], code: str) -> str:
    """从单个 TMDB 翻译条目中取出电影标题或剧集名称。"""
    data = entry.get("data")
    if not isinstance(data, Mapping):
        return ""
    primary = data.get("title") if code == "movie" else data.get("name")
    fallback = data.get("name") if code == "movie" else data.get("title")
    return _clean_text(primary) or _clean_text(fallback)


def _alternative_title(entry: Mapping[str, Any]) -> str:
    """从单个 TMDB 别名条目中取出标题。"""
    return _clean_text(entry.get("title")) or _clean_text(entry.get("name"))


def _title_values(info: Mapping[str, Any], code: str) -> List[str]:
    """收集 TMDB 详情中可用于候选校验的所有标题、原名、译名和别名。"""
    values: List[str] = []

    def add(value: Any) -> None:
        """加入非空标题文本并去重。"""
        text = _clean_text(value)
        if text and text not in values:
            values.append(text)

    add(info.get("title"))
    add(info.get("name"))
    add(info.get("original_title"))
    add(info.get("original_name"))
    for key in ("en_title", "sg_title", "hk_title", "tw_title"):
        add(info.get(key))
    names = info.get("names")
    if isinstance(names, (list, tuple)):
        for name in names:
            add(name)
    for entry in _translation_entries(info):
        add(_translation_title(entry, code))
    for entry in _alternative_entries(info, code):
        add(_alternative_title(entry))
    return values


def _matches_candidate(
    info: Mapping[str, Any], candidate: AIRecognitionResult, code: str
) -> bool:
    """校验 TMDB 详情标题是否确实对应 AI 给出的中文名、英文名之一。"""
    candidate_keys = []
    for value in (candidate.name, candidate.english_name):
        key = _title_key(value)
        if key and key not in candidate_keys:
            candidate_keys.append(key)
    if not candidate_keys:
        return False
    for value in _title_values(info, code):
        info_key = _title_key(value)
        if not info_key:
            continue
        for candidate_key in candidate_keys:
            if info_key == candidate_key:
                return True
            shorter = min(len(info_key), len(candidate_key))
            longer = max(len(info_key), len(candidate_key))
            if shorter >= 4 and shorter / longer >= 0.6 and (
                info_key in candidate_key or candidate_key in info_key
            ):
                # 允许中文副标题或长英文名的包含关系，避免短英文单词误配。
                if _has_han(info_key) or _has_han(candidate_key) or shorter >= 8:
                    return True
    return False


def _select_title(info: Mapping[str, Any], code: str) -> str:
    """选择最终标准片名：优先官方中文名，只有没有中文名时才用英文或原名。"""
    movie = code == "movie"
    localized = _clean_text(info.get("title" if movie else "name"))
    original = _clean_text(info.get("original_title" if movie else "original_name"))
    chinese: List[Tuple[int, int, str]] = []

    def add_chinese(rank: int, value: Any) -> None:
        """收集包含汉字的标题，并记录来源优先级。"""
        text = _clean_text(value)
        if _has_han(text) and text not in [item[2] for item in chinese]:
            chinese.append((rank, len(chinese), text))

    # TMDB 在中文 locale 下返回的本地化标题优先级最高。
    add_chinese(0, localized)
    # 官方 translations 中的中文译名：大陆优先，其次新加坡、其他中文区。
    for entry in _translation_entries(info):
        value = _translation_title(entry, code)
        if not _has_han(value):
            continue
        language = str(entry.get("iso_639_1") or "").strip().casefold()
        region = str(entry.get("iso_3166_1") or "").strip().upper()
        if language.startswith("zh"):
            region_rank = {"CN": 0, "SG": 1}.get(region, 3 if region in {"TW", "HK", "MO"} else 2)
            rank = 10 + region_rank
        else:
            # 某些 TMDB 条目的中文译名标在非 zh 语言记录中，仅在无 zh 记录时兜底。
            rank = 39
        add_chinese(rank, value)
    # alternative_titles 中文别名。
    for entry in _alternative_entries(info, code):
        value = _alternative_title(entry)
        if not _has_han(value):
            continue
        region = str(entry.get("iso_3166_1") or "").strip().upper()
        region_rank = {"CN": 0, "SG": 1}.get(region, 3 if region in {"TW", "HK", "MO"} else 2)
        add_chinese(20 + region_rank, value)
    # 宿主 TmdbApi 投影生成的地区标题与全部译名清单作为补充。
    add_chinese(30, info.get("sg_title"))
    add_chinese(32, info.get("hk_title"))
    add_chinese(34, info.get("tw_title"))
    names = info.get("names")
    if isinstance(names, (list, tuple)):
        for value in names:
            add_chinese(36, value)
    add_chinese(38, original)

    if chinese:
        chinese.sort(key=lambda item: (item[0], item[1]))
        return _simplify_chinese(chinese[0][2])

    # 确认没有中文官方名后，优先英文/国际名，再回退原发行名与当前本地化标题。
    english = _clean_text(info.get("en_title"))
    if english:
        return english
    english_translations: List[Tuple[int, int, str]] = []
    for index, entry in enumerate(_translation_entries(info)):
        value = _translation_title(entry, code)
        if not value or _has_han(value):
            continue
        language = str(entry.get("iso_639_1") or "").strip().casefold()
        if language == "en":
            region = str(entry.get("iso_3166_1") or "").strip().upper()
            region_rank = 0 if region in {"US", "GB"} else 1
            english_translations.append((region_rank, index, value))
    if english_translations:
        english_translations.sort(key=lambda item: (item[0], item[1]))
        return english_translations[0][2]
    if original and not _has_han(original):
        return original
    if localized:
        return localized
    # 最后从所有标题中找英文/非中文候选。
    for value in _title_values(info, code):
        if value and not _has_han(value):
            return value
    return original or localized


def _info_year(info: Mapping[str, Any], code: str) -> Optional[str]:
    """从 TMDB release_date/first_air_date 提取官方年份，失败返回空值。"""
    keys = ("release_date", "first_air_date") if code == "movie" else ("first_air_date", "release_date")
    for key in keys:
        value = _clean_text(info.get(key))
        match = _DATE_YEAR_RE.match(value)
        if match:
            year = int(match.group(1))
            if 1800 <= year <= 2199:
                return f"{year:04d}"
    return normalize_year(info.get("year"))


def _info_tmdb_id(info: Mapping[str, Any]) -> Optional[int]:
    """提取正整数 TMDB ID，缺失或非法返回空值。"""
    raw = info.get("id", info.get("tmdb_id"))
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _year_compatible(info: Mapping[str, Any], code: str, candidate_year: Optional[str]) -> bool:
    """校验 TMDB 年份与 AI 候选年份的关系，防止命中完全无关的旧片。"""
    if not candidate_year:
        return True
    info_year = _info_year(info, code)
    if not info_year:
        return True
    try:
        candidate_value = int(candidate_year)
        info_value = int(info_year)
    except (TypeError, ValueError):
        return True
    if code == "movie":
        # 电影节与正式发行可能跨年，允许一年偏差，不接受明显不同的年份。
        return abs(info_value - candidate_value) <= 1
    # 剧集文件名年份可能是某一季的播出年，而 TMDB first_air_date 是首播年。
    return info_value <= candidate_value + 1


def _media_type_order(candidate: AIRecognitionResult) -> List[str]:
    """确定 TMDB 查询的媒体类型顺序；未知时结合季集或同时尝试电影/剧集。"""
    if candidate.media_type in {"movie", "tv"}:
        return [candidate.media_type]
    if candidate.season is not None or candidate.episode is not None:
        return ["tv"]
    return ["movie", "tv"]


def _query_names(candidate: AIRecognitionResult) -> List[str]:
    """生成候选标题查询顺序：主片名优先，其次英文/国际名。"""
    queries: List[str] = []
    seen = set()
    for value in (candidate.name, candidate.english_name):
        text = _clean_text(value)
        key = _title_key(text)
        if text and key and key not in seen:
            queries.append(text)
            seen.add(key)
    return queries


def resolve_with_tmdb(
    candidate: AIRecognitionResult,
    chain: Any = None,
    media_type_cls: Any = None,
) -> AIRecognitionResult:
    """使用 MoviePilot 的 TMDB 匹配结果复核候选并返回带 TMDB ID 的标准结果。"""
    if chain is None or media_type_cls is None:
        try:
            from app.chain.media import MediaChain
            from app.schemas.types import MediaType
        except Exception as exc:
            raise TMDBMatchError(f"MoviePilot TMDB 接口不可用：{exc}") from exc
        if chain is None:
            chain = MediaChain()
        if media_type_cls is None:
            media_type_cls = MediaType

    queries = _query_names(candidate)
    if not queries:
        raise TMDBMatchError("AI 候选缺少可用于 TMDB 查询的片名")

    attempted: List[str] = []
    for code in _media_type_order(candidate):
        enum_value = getattr(media_type_cls, code.upper(), None)
        if enum_value is None:
            raise TMDBMatchError(f"MoviePilot MediaType 不包含 {code.upper()} 类型")
        for query in queries:
            attempts: List[Tuple[Optional[str], Optional[int]]] = [
                (candidate.year, candidate.season if code == "tv" else None)
            ]
            # 文件名年份可能不是 TMDB 首播年，首次无结果时放宽年份/季号再试一次。
            if candidate.year is not None or candidate.season is not None:
                attempts.append((None, None))
            for year_arg, season_arg in attempts:
                attempted.append(f"{query}[{code}, year={year_arg or '*'}, season={season_arg if season_arg is not None else '*'}]")
                try:
                    info = chain.match_tmdbinfo(
                        name=query,
                        mtype=enum_value,
                        year=year_arg,
                        season=season_arg,
                    )
                except Exception as exc:
                    raise TMDBMatchError(f"查询 MoviePilot TMDB 失败：{exc}") from exc
                if not isinstance(info, Mapping) or not info:
                    continue
                info_code = _type_code(info.get("media_type"), media_type_cls) or code
                if info_code != code:
                    continue
                if not _matches_candidate(info, candidate, info_code):
                    continue
                if not _year_compatible(info, info_code, candidate.year):
                    continue
                title = _select_title(info, info_code)
                tmdb_id = _info_tmdb_id(info)
                if not title or tmdb_id is None:
                    continue
                official_year = _info_year(info, info_code) or candidate.year
                return replace(
                    candidate,
                    name=title,
                    year=official_year,
                    media_type=info_code,
                    tmdb_id=tmdb_id,
                )

    tried = "；".join(attempted[:8])
    raise TMDBMatchError(
        f"TMDB 未验证到与 AI 候选“{candidate.name}”"
        f"{f' ({candidate.year})' if candidate.year else ''} 匹配的条目"
        f"{'（已尝试：' + tried + '）' if tried else ''}"
    )
