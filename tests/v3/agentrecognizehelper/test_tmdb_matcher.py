"""TMDB 校验器测试：中文名优先、英文回退、类型/年份校验、候选回退与错误隔离。"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_DIR = REPO_ROOT / "plugins.v3" / "agentrecognizehelper"


class FakeMediaType(Enum):
    """模拟 MoviePilot v3 的 MediaType 枚举名称。"""

    MOVIE = "电影"
    TV = "电视剧"


class FakeChain:
    """模拟 MoviePilot MediaChain 的 match_tmdbinfo 接口并记录调用参数。"""

    def __init__(self, handler: Callable[..., Any]) -> None:
        """保存按查询参数返回假 TMDB 详情的回调。"""
        self.handler = handler
        self.calls: List[Dict[str, Any]] = []

    def match_tmdbinfo(
        self,
        *,
        name: str = "",
        mtype: Any = None,
        year: Optional[str] = None,
        season: Optional[int] = None,
        imdbid: Optional[str] = None,
    ) -> Any:
        """记录一次 TMDB 匹配调用并返回预设响应。"""
        call = {
            "name": name,
            "mtype": mtype,
            "year": year,
            "season": season,
            "imdbid": imdbid,
        }
        self.calls.append(call)
        return self.handler(**call)


class TMDBMatcherTests(unittest.TestCase):
    """对纯校验逻辑使用注入的假链，不访问真实 TMDB 网络。"""

    @classmethod
    def setUpClass(cls) -> None:
        """用合成包加载 recognizer 与 tmdb_matcher，避免执行插件宿主入口。"""
        cls.pkg_name = "agentrecognizehelper_tmdb_matcher_testpkg"
        cls.package = types.ModuleType(cls.pkg_name)
        cls.package.__path__ = [str(PLUGIN_DIR)]
        sys.modules[cls.pkg_name] = cls.package
        cls.recognizer = importlib.import_module(f"{cls.pkg_name}.recognizer")
        cls.matcher = importlib.import_module(f"{cls.pkg_name}.tmdb_matcher")

    @classmethod
    def tearDownClass(cls) -> None:
        """移除合成包及其子模块。"""
        for name in list(sys.modules):
            if name == cls.pkg_name or name.startswith(cls.pkg_name + "."):
                sys.modules.pop(name, None)

    def candidate(self, **overrides: Any) -> Any:
        """构造默认 TV 候选，可覆盖任意字段。"""
        values: Dict[str, Any] = {
            "name": "不慕浮华守本心",
            "year": "2026",
            "season": 1,
            "episode": None,
            "confidence": 0.93,
            "usage": self.recognizer.TokenUsage(1234, 56, 1290),
            "media_type": "tv",
            "english_name": "The Proud Name",
        }
        values.update(overrides)
        return self.recognizer.AIRecognitionResult(**values)

    @staticmethod
    def tv_info(**overrides: Any) -> Dict[str, Any]:
        """构造带英文占位名与中文官方译名的 TMDB 剧集详情。"""
        info: Dict[str, Any] = {
            "id": 987654,
            "media_type": FakeMediaType.TV,
            "name": "The Proud Name",
            "original_name": "Bu Mu Fu Hua Shou Ben Xin",
            "en_title": "The Proud Name",
            "first_air_date": "2026-01-01",
            "translations": {
                "translations": [
                    {
                        "iso_639_1": "en",
                        "iso_3166_1": "US",
                        "data": {"name": "The Proud Name"},
                    },
                    {
                        "iso_639_1": "zh",
                        "iso_3166_1": "CN",
                        "data": {"name": "不慕浮华守本心"},
                    },
                ]
            },
            "alternative_titles": {"results": []},
        }
        info.update(overrides)
        return info

    @staticmethod
    def movie_info(**overrides: Any) -> Dict[str, Any]:
        """构造 TMDB 电影详情。"""
        info: Dict[str, Any] = {
            "id": 54321,
            "media_type": FakeMediaType.MOVIE,
            "title": "Some Film",
            "original_title": "Some Film",
            "en_title": "Some Film",
            "release_date": "2024-05-01",
            "translations": {"translations": []},
            "alternative_titles": {"titles": []},
        }
        info.update(overrides)
        return info

    def test_chinese_title_preferred_and_tmdb_identity_added(self) -> None:
        """TMDB 返回英文占位名与中文官译时，优先中文并回填真实 TMDB ID 和官方年份。"""
        info = self.tv_info()
        chain = FakeChain(lambda **kwargs: info if kwargs["name"] == "不慕浮华守本心" else None)
        resolved = self.matcher.resolve_with_tmdb(self.candidate(), chain, FakeMediaType)

        self.assertEqual(resolved.name, "不慕浮华守本心")
        self.assertEqual(resolved.year, "2026")
        self.assertEqual(resolved.media_type, "tv")
        self.assertEqual(resolved.tmdb_id, 987654)
        self.assertEqual(resolved.season, 1)
        self.assertEqual(resolved.confidence, 0.93)
        self.assertEqual(resolved.usage.as_dict(), {"input_tokens": 1234, "output_tokens": 56, "total_tokens": 1290})
        self.assertEqual(resolved.summary(), "不慕浮华守本心 (2026) S01 TMDB:987654")
        self.assertEqual(len(chain.calls), 1)
        self.assertEqual(
            chain.calls[0],
            {
                "name": "不慕浮华守本心",
                "mtype": FakeMediaType.TV,
                "year": "2026",
                "season": 1,
                "imdbid": None,
            },
        )

    def test_localized_chinese_title_wins_over_english_title(self) -> None:
        """TMDB 中文 locale 已返回中文标题时直接采用它，而不是 en_title。"""
        info = self.tv_info(name="官方简体中文名")
        chain = FakeChain(lambda **kwargs: info)
        resolved = self.matcher.resolve_with_tmdb(
            self.candidate(name="官方简体中文名", english_name="Official English"), chain, FakeMediaType
        )
        self.assertEqual(resolved.name, "官方简体中文名")
        self.assertEqual(resolved.tmdb_id, 987654)

    def test_region_preference_chooses_simplified_cn_translation(self) -> None:
        """没有本地化中文标题时，优先 CN 官方译名而不是英文或繁体地区译名。"""
        info = self.tv_info(
            name="English Only Name",
            en_title="English Only Name",
            translations={
                "translations": [
                    {"iso_639_1": "zh", "iso_3166_1": "TW", "data": {"name": "繁體中文名"}},
                    {"iso_639_1": "zh", "iso_3166_1": "CN", "data": {"name": "简体中文名"}},
                ]
            },
        )
        candidate = self.candidate(name="简体中文名", english_name="English Only Name")
        resolved = self.matcher.resolve_with_tmdb(candidate, FakeChain(lambda **kwargs: info), FakeMediaType)
        self.assertEqual(resolved.name, "简体中文名")

    def test_english_title_used_when_no_chinese_title_exists(self) -> None:
        """TMDB 完全无中文标题时回退英文官方名，不能用拼音占位名。"""
        info = self.tv_info(
            name="Some Original Language Name",
            original_name="Some Original Language Name",
            en_title="Official English Name",
            translations={
                "translations": [
                    {"iso_639_1": "en", "iso_3166_1": "US", "data": {"name": "Official English Name"}},
                ]
            },
        )
        candidate = self.candidate(name="Official English Name", english_name="Official English Name")
        resolved = self.matcher.resolve_with_tmdb(candidate, FakeChain(lambda **kwargs: info), FakeMediaType)
        self.assertEqual(resolved.name, "Official English Name")
        self.assertEqual(resolved.tmdb_id, 987654)

        no_en_field = self.tv_info(
            name="Original Foreign Title",
            original_name="Original Foreign Title",
            en_title="",
            translations={
                "translations": [
                    {"iso_639_1": "en", "iso_3166_1": "GB", "data": {"name": "UK English Title"}},
                ]
            },
        )
        # 候选名称与详情标题不匹配时会被拒绝；用原名作为候选验证英文翻译选择。
        candidate2 = self.candidate(
            name="Original Foreign Title", english_name="Original Foreign Title"
        )
        resolved2 = self.matcher.resolve_with_tmdb(candidate2, FakeChain(lambda **kwargs: no_en_field), FakeMediaType)
        self.assertEqual(resolved2.name, "UK English Title")

    def test_original_english_title_used_when_no_translation(self) -> None:
        """既无中文名也无 en_title/翻译时，使用 TMDB 原发行名。"""
        info = self.tv_info(
            name="Original English Show",
            original_name="Original English Show",
            en_title="",
            translations={"translations": []},
        )
        candidate = self.candidate(name="Original English Show", english_name="Original English Show")
        resolved = self.matcher.resolve_with_tmdb(candidate, FakeChain(lambda **kwargs: info), FakeMediaType)
        self.assertEqual(resolved.name, "Original English Show")

    def test_english_name_query_fallback_when_chinese_guess_not_found(self) -> None:
        """中文候选查询不到时尝试模型给出的英文名，并最终返回 TMDB 中文官方名。"""
        info = self.tv_info()
        chain = FakeChain(lambda **kwargs: info if kwargs["name"] == "The Proud Name" else None)
        candidate = self.candidate(name="模型猜的中文名", english_name="The Proud Name")
        resolved = self.matcher.resolve_with_tmdb(candidate, chain, FakeMediaType)
        self.assertEqual(resolved.name, "不慕浮华守本心")
        self.assertEqual(resolved.tmdb_id, 987654)
        self.assertEqual([call["name"] for call in chain.calls], ["模型猜的中文名", "模型猜的中文名", "The Proud Name"])

    def test_year_relaxation_retries_without_year_and_season(self) -> None:
        """带年份/季号查询不到时去掉年份与季号再查一次，仍须通过标题与类型验证。"""
        info = self.tv_info(first_air_date="2023-04-01")
        chain = FakeChain(lambda **kwargs: info if kwargs["year"] is None and kwargs["season"] is None else None)
        candidate = self.candidate(year="2026", season=2)
        resolved = self.matcher.resolve_with_tmdb(candidate, chain, FakeMediaType)
        self.assertEqual(resolved.name, "不慕浮华守本心")
        self.assertEqual(resolved.year, "2023")
        self.assertEqual(resolved.tmdb_id, 987654)
        self.assertEqual(
            [(c["year"], c["season"]) for c in chain.calls],
            [("2026", 2), (None, None)],
        )

    def test_movie_type_uses_movie_enum(self) -> None:
        """电影候选查询电影枚举并返回官方年份与 TMDB ID。"""
        info = self.movie_info()
        chain = FakeChain(lambda **kwargs: info if kwargs["name"] == "Some Film" else None)
        candidate = self.candidate(
            name="Some Film", english_name=None, media_type="movie", year="2024", season=None
        )
        resolved = self.matcher.resolve_with_tmdb(candidate, chain, FakeMediaType)
        self.assertEqual(resolved.name, "Some Film")
        self.assertEqual(resolved.year, "2024")
        self.assertEqual(resolved.media_type, "movie")
        self.assertEqual(resolved.tmdb_id, 54321)
        self.assertEqual(resolved.summary(), "Some Film (2024) TMDB:54321")
        self.assertEqual(chain.calls[0]["mtype"], FakeMediaType.MOVIE)
        self.assertIsNone(chain.calls[0]["season"])

    def test_unknown_type_uses_tv_when_season_present_else_tries_movie_then_tv(self) -> None:
        """缺少 media_type 时季集可判定剧集；完全未知则先电影后剧集。"""
        tv_chain = FakeChain(lambda **kwargs: self.tv_info())
        candidate_tv = self.candidate(media_type=None, season=1, episode=2)
        self.matcher.resolve_with_tmdb(candidate_tv, tv_chain, FakeMediaType)
        self.assertTrue(tv_chain.calls)
        self.assertTrue(all(call["mtype"] == FakeMediaType.TV for call in tv_chain.calls))

        both_chain = FakeChain(
            lambda **kwargs: self.tv_info() if kwargs["mtype"] == FakeMediaType.TV else None
        )
        candidate_unknown = self.candidate(media_type=None, season=None, episode=None)
        resolved = self.matcher.resolve_with_tmdb(candidate_unknown, both_chain, FakeMediaType)
        self.assertEqual(resolved.media_type, "tv")
        self.assertEqual(
            [call["mtype"] for call in both_chain.calls],
            [
                FakeMediaType.MOVIE,
                FakeMediaType.MOVIE,
                FakeMediaType.MOVIE,
                FakeMediaType.MOVIE,
                FakeMediaType.TV,
            ],
        )

    def test_unrelated_tmdb_result_is_rejected(self) -> None:
        """TMDB 返回标题完全无关时不得写回，即使宿主 match 返回了对象。"""
        info = self.tv_info(name="完全无关的剧", en_title="Unrelated Show", translations={})
        chain = FakeChain(lambda **kwargs: info)
        with self.assertRaises(self.matcher.TMDBMatchError) as context:
            self.matcher.resolve_with_tmdb(self.candidate(), chain, FakeMediaType)
        self.assertIn("TMDB 未验证到", str(context.exception))

    def test_movie_year_mismatch_is_rejected(self) -> None:
        """电影年份相差超过一年时拒绝错误命中，避免同名翻拍错配。"""
        info = self.movie_info(release_date="2024-01-01")
        chain = FakeChain(lambda **kwargs: info)
        candidate = self.candidate(
            name="Some Film", english_name=None, media_type="movie", year="1990", season=None
        )
        with self.assertRaises(self.matcher.TMDBMatchError):
            self.matcher.resolve_with_tmdb(candidate, chain, FakeMediaType)
        self.assertEqual([c["year"] for c in chain.calls], ["1990", None])

    def test_missing_tmdb_id_or_all_empty_results_raise(self) -> None:
        """没有可用结果或 TMDB 详情缺少正整数 ID 都抛出 TMDBMatchError。"""
        empty_chain = FakeChain(lambda **kwargs: None)
        with self.assertRaises(self.matcher.TMDBMatchError) as context:
            self.matcher.resolve_with_tmdb(self.candidate(), empty_chain, FakeMediaType)
        self.assertIn("未验证到", str(context.exception))

        bad_info = self.tv_info(id=None)
        with self.assertRaises(self.matcher.TMDBMatchError):
            self.matcher.resolve_with_tmdb(self.candidate(), FakeChain(lambda **kwargs: bad_info), FakeMediaType)

    def test_chain_exception_wrapped_with_tmdb_context(self) -> None:
        """宿主 TMDB 查询异常转换为可读的 TMDBMatchError，保留原因。"""
        def explode(**kwargs: Any) -> Any:
            """模拟宿主 TMDB 连接异常。"""
            raise RuntimeError("tmdb upstream down")

        with self.assertRaises(self.matcher.TMDBMatchError) as context:
            self.matcher.resolve_with_tmdb(self.candidate(), FakeChain(explode), FakeMediaType)
        self.assertIn("查询 MoviePilot TMDB 失败", str(context.exception))
        self.assertIn("tmdb upstream down", str(context.exception))

    def test_missing_host_import_reports_tmdb_interface_error(self) -> None:
        """宿主未提供 MediaChain 时给出明确错误而不是向事件总线抛出原始导入异常。"""
        with self.assertRaises(self.matcher.TMDBMatchError):
            self.matcher.resolve_with_tmdb(self.candidate(), None, None)


if __name__ == "__main__":
    unittest.main()
