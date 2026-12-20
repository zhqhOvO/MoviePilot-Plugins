"""智能体辅助识别插件测试：生命周期、模型调用衔接、置信度、缓存、历史和页面。"""

from __future__ import annotations

import copy
import importlib
import json
import sys
import types
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_PARENT = REPO_ROOT / "plugins.v3"
PACKAGE_FILE = REPO_ROOT / "package.v3.json"


class FakeLogger:
    """收集插件日志，便于断言调用结果和错误提示。"""

    def __init__(self) -> None:
        """初始化日志缓冲区。"""
        self.messages: List[Tuple[str, str]] = []

    def _append(self, level: str, message: Any) -> None:
        """记录一条日志。"""
        self.messages.append((level, str(message)))

    def info(self, message: Any) -> None:
        """记录 INFO 日志。"""
        self._append("info", message)

    def warning(self, message: Any) -> None:
        """记录 WARNING 日志。"""
        self._append("warning", message)

    def debug(self, message: Any) -> None:
        """记录 DEBUG 日志。"""
        self._append("debug", message)

    def error(self, message: Any) -> None:
        """记录 ERROR 日志。"""
        self._append("error", message)

    def clear(self) -> None:
        """清空已收集的日志。"""
        self.messages.clear()


class FakeEventManager:
    """模拟宿主 EventManager 的注册、启停、检查和链式派发。"""

    def __init__(self) -> None:
        """初始化空注册表。"""
        self.handlers: Dict[str, Tuple[Any, Any]] = {}
        self.enabled: set[str] = set()

    @staticmethod
    def _key(target: Any) -> str:
        """按模块名和限定名生成处理器标识。"""
        return f"{target.__module__}.{target.__qualname__}"

    def reset(self) -> None:
        """清空注册表和启用状态。"""
        self.handlers.clear()
        self.enabled.clear()

    def register(self, event_type: Any):
        """返回与真实 EventManager 相同用法的注册装饰器。"""

        def decorator(handler: Any) -> Any:
            """保存处理器并返回原函数。"""
            self.handlers[self._key(handler)] = (event_type, handler)
            return handler

        return decorator

    def enable_event_handler(self, target: Any) -> None:
        """启用指定处理器。"""
        self.enabled.add(self._key(target))

    def disable_event_handler(self, target: Any) -> None:
        """禁用指定处理器。"""
        self.enabled.discard(self._key(target))

    def check(self, event_type: Any) -> bool:
        """检查是否存在已注册且启用的处理器。"""
        return any(
            registered_type == event_type and key in self.enabled
            for key, (registered_type, _handler) in self.handlers.items()
        )

    def send(self, event_type: Any, event: Any) -> None:
        """把事件同步派发给匹配且已启用的处理器。"""
        for key, (registered_type, handler) in list(self.handlers.items()):
            if registered_type == event_type and key in self.enabled:
                handler(event)


class FakeEvent:
    """仅保存 event_data 的最小事件对象。"""

    def __init__(self, event_data: Any) -> None:
        """保存事件载荷。"""
        self.event_data = event_data


class FakeSettings:
    """模拟插件可读取的运行时系统设置，仅包含展示和缓存隔离需要的模型字段。"""

    LLM_PROVIDER = "deepseek"
    LLM_MODEL = "deepseek-chat"
    RECOGNIZE_PLUGIN_FIRST = False
    API_TOKEN = "test-api-token"


class FakeResponse:
    """模拟 MoviePilot 统一 API Response。"""

    def __init__(
        self, success: bool, message: str = "", data: Optional[Dict[str, Any]] = None
    ) -> None:
        """保存 API 状态、提示文本和响应数据。"""
        self.success = success
        self.message = message
        self.data = data


class FakePluginBase:
    """模拟插件基类的数据存取；使用类级存储模拟重载后的持久化数据。"""

    data_store: Dict[str, Any] = {}
    notifications: List[Dict[str, Any]] = []

    def get_data(self, key: str, plugin_id: Optional[str] = None) -> Any:
        """从共享假数据表读取深拷贝，模拟数据库反序列化。"""
        return copy.deepcopy(self.data_store.get(key))

    def save_data(self, key: str, value: Any, plugin_id: Optional[str] = None) -> None:
        """向共享假数据表写入深拷贝。"""
        self.data_store[key] = copy.deepcopy(value)

    def post_message(self, **kwargs: Any) -> None:
        """记录插件通过宿主通知渠道发送的消息。"""
        self.notifications.append(copy.deepcopy(kwargs))


class AgentRecognizeHelperPluginTests(unittest.TestCase):
    """覆盖插件配置、AI 回填、缓存与持久化历史的完整行为。"""

    @classmethod
    def setUpClass(cls) -> None:
        """安装 app.sdk 等宿主替身，再导入真实插件包。"""
        cls.manager = FakeEventManager()
        cls.fake_logger = FakeLogger()
        cls.fake_settings = FakeSettings()
        cls._saved_modules: Dict[str, Any] = {}

        def install(name: str, module: types.ModuleType) -> None:
            """登记替身模块并保存原有模块以便测试结束后恢复。"""
            cls._saved_modules[name] = sys.modules.get(name)
            sys.modules[name] = module

        app = types.ModuleType("app")
        app.__path__ = []
        plugins_module = types.ModuleType("app.plugins")
        plugins_module._PluginBase = FakePluginBase
        schemas = types.ModuleType("app.schemas")
        schemas.__path__ = []
        schemas.Response = FakeResponse
        schema_types = types.ModuleType("app.schemas.types")

        class FakeChainEventType:
            """提供插件用到的链式事件枚举成员。"""

            NameRecognize = "name.recognize"

        schema_types.ChainEventType = FakeChainEventType

        class FakeMessageType:
            """提供插件通知使用的消息场景枚举成员。"""

            Plugin = "插件"

        schema_types.MessageType = FakeMessageType
        sdk = types.ModuleType("app.sdk")
        sdk.__path__ = []
        config_module = types.ModuleType("app.sdk.config")
        config_module.settings = cls.fake_settings
        events = types.ModuleType("app.sdk.events")
        events.Event = FakeEvent
        events.eventmanager = cls.manager
        logging_module = types.ModuleType("app.sdk.logging")
        logging_module.logger = cls.fake_logger
        app.plugins = plugins_module
        app.schemas = schemas
        schemas.types = schema_types
        app.sdk = sdk
        sdk.config = config_module
        sdk.events = events
        sdk.logging = logging_module

        for name, module in (
            ("app", app),
            ("app.plugins", plugins_module),
            ("app.schemas", schemas),
            ("app.schemas.types", schema_types),
            ("app.sdk", sdk),
            ("app.sdk.config", config_module),
            ("app.sdk.events", events),
            ("app.sdk.logging", logging_module),
        ):
            install(name, module)

        cls._saved_path = list(sys.path)
        sys.path.insert(0, str(PLUGIN_PARENT))
        cls.plugin_module = importlib.import_module("agentrecognizehelper")
        cls.plugin_cls = cls.plugin_module.AgentRecognizeHelper
        cls.result_cls = cls.plugin_module.AIRecognitionResult
        cls.error_cls = cls.plugin_module.AIRecognitionError
        cls.token_cls = cls.plugin_module.TokenUsage
        cls.event_type = FakeChainEventType.NameRecognize
        cls.original_recognize_filename = cls.plugin_module.recognize_filename
        cls.original_resolve_with_tmdb = cls.plugin_module.resolve_with_tmdb

    @classmethod
    def tearDownClass(cls) -> None:
        """移除测试包与宿主替身，恢复导入环境。"""
        for name in list(sys.modules):
            if name == "agentrecognizehelper" or name.startswith("agentrecognizehelper."):
                sys.modules.pop(name, None)
        for name, original in cls._saved_modules.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original
        sys.path[:] = cls._saved_path

    def setUp(self) -> None:
        """每个测试使用独立的注册表、日志、模型替身和插件实例。"""
        self.manager.reset()
        self.fake_logger.clear()
        FakePluginBase.data_store.clear()
        FakePluginBase.notifications.clear()
        self.fake_settings.LLM_PROVIDER = "deepseek"
        self.fake_settings.LLM_MODEL = "deepseek-chat"
        self.fake_settings.RECOGNIZE_PLUGIN_FIRST = False
        self.calls: List[Dict[str, Any]] = []
        self.resolve_calls: List[Any] = []
        self.next_result: Any = self.make_result()
        self.next_error: Optional[BaseException] = None

        def fake_recognize_filename(
            filename: str, prompt: Optional[str], timeout_seconds: float
        ) -> Any:
            """记录插件传给识别客户端的参数，并返回测试预设的结果或异常。"""
            self.calls.append(
                {
                    "filename": filename,
                    "prompt": prompt,
                    "timeout_seconds": timeout_seconds,
                }
            )
            if self.next_error is not None:
                raise self.next_error
            return self.next_result

        self.plugin_module.recognize_filename = fake_recognize_filename

        def fake_resolve_with_tmdb(candidate: Any) -> Any:
            """默认测试替身原样返回 AI 候选；专项测试会替换为 TMDB 解析结果。"""
            self.resolve_calls.append(candidate)
            return candidate

        self.plugin_module.resolve_with_tmdb = fake_resolve_with_tmdb
        self.plugin = self.plugin_cls()

    def tearDown(self) -> None:
        """停止插件并恢复真实的识别客户端入口。"""
        self.plugin.stop_service()
        self.plugin_module.recognize_filename = self.original_recognize_filename
        self.plugin_module.resolve_with_tmdb = self.original_resolve_with_tmdb

    def make_result(
        self,
        name: str = "狂飙",
        year: Optional[str] = "2023",
        season: Optional[int] = 1,
        episode: Optional[int] = 8,
        confidence: float = 0.93,
        usage: Any = None,
        media_type: Optional[str] = None,
        english_name: Optional[str] = None,
        tmdb_id: Optional[int] = None,
    ) -> Any:
        """构造一个预设的 AI 识别结果。"""
        return self.result_cls(
            name=name,
            year=year,
            season=season,
            episode=episode,
            confidence=confidence,
            usage=usage or self.token_cls(),
            media_type=media_type,
            english_name=english_name,
            tmdb_id=tmdb_id,
        )

    def _init(self, rules: Optional[Dict[str, Any]] = None, enabled: bool = True) -> None:
        """用给定附加配置初始化当前测试的插件实例。"""
        config: Dict[str, Any] = {"enabled": enabled, "only_organize": False}
        if rules:
            config.update(rules)
        self.plugin.init_plugin(config)

    @staticmethod
    def _page_text(page: Any) -> str:
        """递归提取页面 JSON 中的全部展示文本。"""
        texts: List[str] = []

        def walk(node: Any) -> None:
            """遍历页面节点并收集 text 字段。"""
            if isinstance(node, dict):
                if isinstance(node.get("text"), str):
                    texts.append(node["text"])
                props = node.get("props")
                if isinstance(props, dict) and isinstance(props.get("text"), str):
                    texts.append(props["text"])
                content = node.get("content")
                if isinstance(content, list):
                    for child in content:
                        walk(child)
            elif isinstance(node, list):
                for child in node:
                    walk(child)

        walk(page)
        return "\n".join(texts)

    def _invoke_from_module(self, module_name: str, event: Any) -> Any:
        """从指定模块名的假调用帧触发处理器，验证整理链调用栈识别。"""
        namespace: Dict[str, Any] = {"__name__": module_name}
        exec(
            "def invoke(handler, target):\n    return handler(target)\n",
            namespace,
        )
        return namespace["invoke"](self.plugin.recognize, event)

    def test_disabled_plugin_does_not_register_or_call_ai(self) -> None:
        """未启用时不响应事件、不消耗模型额度，也不写历史。"""
        self._init(enabled=False)
        self.assertFalse(self.plugin.get_state())
        self.assertFalse(self.manager.check(self.event_type))
        data = {"title": "狂飙.S01E08.mp4"}
        self.manager.send(self.event_type, FakeEvent(data))
        self.assertEqual(data, {"title": "狂飙.S01E08.mp4"})
        self.assertEqual(self.calls, [])
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 0)

    def test_enabled_plugin_calls_ai_and_writes_recognition_fields(self) -> None:
        """启用后把原始文件名、提示词和超时传给内置模型，并回填识别结果。"""
        self._init({"prompt": "自定义识别提示词", "timeout": 75, "confidence_threshold": 0.5})
        self.assertTrue(self.plugin.get_state())
        self.assertTrue(self.manager.check(self.event_type))
        self.assertEqual(len(self.manager.handlers), 1)
        data = {"title": "【站点】狂飙.S01E08.2160p.WEB-DL.mkv"}
        self.manager.send(self.event_type, FakeEvent(data))
        self.assertEqual(data["title"], "【站点】狂飙.S01E08.2160p.WEB-DL.mkv")
        self.assertEqual(data["name"], "狂飙")
        self.assertEqual(data["year"], "2023")
        self.assertEqual(data["season"], 1)
        self.assertEqual(data["episode"], 8)
        self.assertEqual(data["source_plugin"], "AgentRecognizeHelper")
        self.assertEqual(
            self.calls,
            [
                {
                    "filename": "【站点】狂飙.S01E08.2160p.WEB-DL.mkv",
                    "prompt": "自定义识别提示词",
                    "timeout_seconds": 75.0,
                }
            ],
        )
        self.assertEqual(self.plugin._cache_count(), 1)
        history = self.plugin._history_snapshot()
        self.assertEqual(history["total_hits"], 1)
        self.assertEqual(history["recent"][0]["result"], "狂飙 (2023) S01E08")
        self.assertEqual(history["recent"][0]["confidence"], "0.93")
        self.assertTrue(history["recent"][0]["source"].startswith("AI · "))
        self.assertTrue(
            any("AI 识别成功" in message for _level, message in self.fake_logger.messages)
        )
        page_text = self._page_text(self.plugin.get_page())
        self.assertIn("deepseek / deepseek-chat", page_text)
        self.assertIn("内存缓存 1 条成功结果", page_text)
        self.assertIn("累计识别命中 1 次", page_text)
        self.assertIn("狂飙 (2023) S01E08", page_text)

    def test_defaults_use_builtin_model_without_extra_credentials(self) -> None:
        """未填写可选项时使用默认提示词、120 秒超时与 0.6 阈值，只传 streaming=False。"""
        self._init()
        self.assertEqual(self.plugin._timeout, 120.0)
        self.assertEqual(self.plugin._confidence_threshold, 0.6)
        self.assertEqual(self.plugin._prompt, self.plugin_module.DEFAULT_PROMPT)
        data = {"title": "三体.S01E02.mkv"}
        self.next_result = self.make_result("三体", "2023", 1, 2, 0.9)
        self.plugin.recognize(FakeEvent(data))
        self.assertEqual(data["name"], "三体")
        self.assertEqual(self.calls[0]["prompt"], self.plugin_module.DEFAULT_PROMPT)
        self.assertEqual(self.calls[0]["timeout_seconds"], 120.0)
        self.assertTrue(
            any("deepseek / deepseek-chat" in message for _l, message in self.fake_logger.messages)
        )

    def test_init_without_config_reads_saved_config_when_host_supports_it(self) -> None:
        """旧版/重载路径传入 None 时读取宿主已保存配置，并安全解析字符串布尔值。"""
        self.plugin.get_config = lambda: {
            "enabled": "true",
            "only_organize": "false",
            "timeout": "45",
            "confidence_threshold": "0.75",
            "notify": "false",
        }
        self.plugin.init_plugin(None)
        self.assertTrue(self.plugin.get_state())
        self.assertFalse(self.plugin._only_organize)
        self.assertEqual(self.plugin._timeout, 45.0)
        self.assertEqual(self.plugin._confidence_threshold, 0.75)
        self.assertFalse(self.plugin._notify)

    def test_low_confidence_result_is_not_written_or_cached(self) -> None:
        """低于阈值的模型结果被放弃，事件保持原样，下一次仍可重新调用模型。"""
        self.next_result = self.make_result(confidence=0.4)
        self._init()
        for attempt in range(2):
            data = {"title": "不确定的文件名.mkv"}
            self.plugin.recognize(FakeEvent(data))
            self.assertEqual(data, {"title": "不确定的文件名.mkv"})
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.plugin._cache_count(), 0)
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 0)
        self.assertTrue(
            any("低于阈值" in message for _l, message in self.fake_logger.messages)
        )

        self._init({"confidence_threshold": 0.3})
        data = {"title": "现在可以接受.mkv"}
        self.plugin.recognize(FakeEvent(data))
        self.assertEqual(data["name"], "狂飙")
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 1)
        self.assertEqual(self.plugin._cache_count(), 1)

    def test_success_cache_avoids_duplicate_model_calls_and_isolates_models(self) -> None:
        """同模型同标题命中内存缓存；切换内置模型后缓存自动隔离并重新调用。"""
        self._init()
        first = {"title": "狂飙.S01E08.mp4"}
        self.manager.send(self.event_type, FakeEvent(first))
        second = {"title": "狂飙.S01E08.mp4"}
        self.manager.send(self.event_type, FakeEvent(second))
        self.assertEqual(first["name"], "狂飙")
        self.assertEqual(second["name"], "狂飙")
        self.assertEqual(len(self.calls), 1)
        history = self.plugin._history_snapshot()
        self.assertEqual(history["total_hits"], 2)
        self.assertEqual(history["recent"][0]["source"], "缓存")
        self.assertTrue(history["recent"][1]["source"].startswith("AI · "))
        self.assertEqual(self.plugin._cache_count(), 1)
        self.assertTrue(
            any("命中识别缓存" in message for _l, message in self.fake_logger.messages)
        )

        self.fake_settings.LLM_MODEL = "another-model"
        third = {"title": "狂飙.S01E08.mp4"}
        self.manager.send(self.event_type, FakeEvent(third))
        self.assertEqual(third["name"], "狂飙")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.plugin._cache_count(), 2)
        self.assertIn("another-model", self.plugin._model_label())

    def test_existing_result_is_not_overwritten_and_does_not_call_ai(self) -> None:
        """已有其他插件结果或已有片名时直接跳过，不重复请求模型。"""
        self._init()
        for data in (
            {"title": "狂飙.S01E01.mp4", "name": "已有片名", "source_plugin": "Other"},
            {"title": "狂飙.S01E01.mp4", "name": "已有片名"},
            {"title": "狂飙.S01E01.mp4", "source_plugin": "Other"},
        ):
            with self.subTest(data=data):
                before = copy.deepcopy(data)
                self.plugin.recognize(FakeEvent(data))
                self.assertEqual(data, before)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 0)

    def test_malformed_events_are_ignored_without_calling_ai(self) -> None:
        """空事件、非字典载荷、空标题和非字符串标题都安全跳过。"""
        self._init()
        self.plugin.recognize(None)
        self.plugin.recognize(FakeEvent(None))
        self.plugin.recognize(FakeEvent({"title": 123}))
        self.plugin.recognize(FakeEvent({"title": "   "}))
        self.plugin.recognize(FakeEvent({}))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 0)

    def test_ai_error_is_logged_shown_on_page_and_does_not_change_event(self) -> None:
        """调用超时或失败时不回填、不缓存，详情页展示最近一次失败原因。"""
        self.next_error = self.error_cls("调用内置智能体超时（120 秒）")
        self._init()
        data = {"title": "超时的文件.S01E01.mkv"}
        self.plugin.recognize(FakeEvent(data))
        self.assertEqual(data, {"title": "超时的文件.S01E01.mkv"})
        self.assertEqual(self.plugin._cache_count(), 0)
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 0)
        self.assertTrue(
            any(
                level == "warning" and "AI 识别失败" in message
                for level, message in self.fake_logger.messages
            )
        )
        page_text = self._page_text(self.plugin.get_page())
        self.assertIn("最近一次失败", page_text)
        self.assertIn("调用内置智能体超时", page_text)
        self.assertIn("超时的文件.S01E01.mkv", page_text)

        self.next_error = None
        good = {"title": "恢复后的文件.mkv"}
        self.plugin.recognize(FakeEvent(good))
        self.assertEqual(good["name"], "狂飙")
        self.assertIsNone(self.plugin._last_error)
        self.assertNotIn("最近一次失败", self._page_text(self.plugin.get_page()))

    def test_unexpected_exception_is_isolated_and_reported(self) -> None:
        """客户端抛出非预期异常时只记录警告，不向事件总线传播。"""
        self.next_error = RuntimeError("unexpected boom")
        self._init()
        data = {"title": "异常文件.mkv"}
        self.plugin.recognize(FakeEvent(data))
        self.assertEqual(data, {"title": "异常文件.mkv"})
        self.assertIsNotNone(self.plugin._last_error)
        assert self.plugin._last_error is not None
        self.assertIn("未预期异常", self.plugin._last_error["message"])
        self.assertIn("unexpected boom", self.plugin._last_error["message"])

    def test_reinitialize_replaces_handler_resets_cache_and_stop_disables(self) -> None:
        """重复初始化不产生重复处理器；新配置覆盖旧值并清空缓存，停止后不再响应。"""
        self._init({"prompt": "第一版提示词", "timeout": 30})
        self.assertEqual(len(self.manager.handlers), 1)
        first = {"title": "第一次.mkv"}
        self.manager.send(self.event_type, FakeEvent(first))
        self.assertEqual(first["name"], "狂飙")
        self.assertEqual(self.plugin._cache_count(), 1)
        self.assertEqual(self.calls[-1]["prompt"], "第一版提示词")
        self.assertEqual(self.calls[-1]["timeout_seconds"], 30.0)

        self._init({"prompt": "第二版提示词", "timeout": 90})
        self.assertEqual(len(self.manager.handlers), 1)
        self.assertEqual(self.plugin._cache_count(), 0)
        self.assertTrue(self.manager.check(self.event_type))
        second = {"title": "第二次.mkv"}
        self.manager.send(self.event_type, FakeEvent(second))
        self.assertEqual(second["name"], "狂飙")
        self.assertEqual(self.calls[-1]["prompt"], "第二版提示词")
        self.assertEqual(self.calls[-1]["timeout_seconds"], 90.0)
        self.assertEqual(len(self.calls), 2)

        self.plugin.stop_service()
        self.assertFalse(self.plugin.get_state())
        self.assertFalse(self.manager.check(self.event_type))
        after_stop = {"title": "停止后.mkv"}
        self.manager.send(self.event_type, FakeEvent(after_stop))
        self.assertEqual(after_stop, {"title": "停止后.mkv"})
        self.assertEqual(len(self.calls), 2)

    def test_config_values_are_clamped_and_blank_prompt_uses_default(self) -> None:
        """数值配置兼容字符串并限制范围；空白提示词恢复默认值。"""
        self._init({"timeout": "999", "confidence_threshold": "-1", "prompt": "   "})
        self.assertEqual(self.plugin._timeout, 300.0)
        self.assertEqual(self.plugin._confidence_threshold, 0.0)
        self.assertEqual(self.plugin._prompt, self.plugin_module.DEFAULT_PROMPT)
        self.assertFalse(self.plugin._notify)
        self.assertTrue(self.plugin._notify_on_success)
        self.assertFalse(self.plugin._notify_on_failure)
        self._init(
            {
                "timeout": "5",
                "confidence_threshold": "2",
                "prompt": "  自定义  ",
                "notify": True,
                "notify_success": False,
                "notify_failure": True,
            }
        )
        self.assertEqual(self.plugin._timeout, 10.0)
        self.assertEqual(self.plugin._confidence_threshold, 1.0)
        self.assertEqual(self.plugin._prompt, "自定义")
        self.assertTrue(self.plugin._notify)
        self.assertFalse(self.plugin._notify_on_success)
        self.assertTrue(self.plugin._notify_on_failure)
        self._init({"timeout": "abc", "confidence_threshold": "nan", "prompt": "有效提示词"})
        self.assertEqual(self.plugin._timeout, 120.0)
        self.assertEqual(self.plugin._confidence_threshold, 0.6)
        self.assertEqual(self.plugin._prompt, "有效提示词")
        self._init({"only_organize": True})
        self.assertTrue(self.plugin._only_organize)
        self._init({"only_organize": False})
        self.assertFalse(self.plugin._only_organize)

    def test_history_persists_across_reload_and_keeps_latest_thirty(self) -> None:
        """历史跨实例重新加载，累计次数不丢失，最近记录只保留最新 30 条。"""
        config = {"enabled": True, "only_organize": False, "confidence_threshold": 0.5}
        self.plugin.init_plugin(config)
        for index in range(1, 36):
            data = {"title": f"AI测试.S01E{index:02d}.mp4"}
            self.plugin.recognize(FakeEvent(data))
            self.assertEqual(data["name"], "狂飙")
        self.assertEqual(len(self.calls), 35)
        history = self.plugin._history_snapshot()
        self.assertEqual(history["total_hits"], 35)
        self.assertEqual(len(history["recent"]), 30)
        self.assertEqual(history["recent"][0]["title"], "AI测试.S01E35.mp4")
        self.assertEqual(history["recent"][-1]["title"], "AI测试.S01E06.mp4")

        reloaded = self.plugin_cls()
        try:
            reloaded.init_plugin(config)
            loaded_history = reloaded._history_snapshot()
            self.assertEqual(loaded_history["total_hits"], 35)
            self.assertEqual(len(loaded_history["recent"]), 30)
            self.assertEqual(loaded_history["recent"][0]["title"], "AI测试.S01E35.mp4")
            self.assertEqual(loaded_history["recent"][-1]["title"], "AI测试.S01E06.mp4")
            self.assertEqual(reloaded._cache_count(), 0)
        finally:
            reloaded.stop_service()

    def test_history_save_failure_does_not_break_ai_writeback(self) -> None:
        """历史持久化异常只记录警告，识别结果和内存缓存仍正常生效。"""

        class FailingHistoryPlugin(self.plugin_cls):
            """模拟插件数据表暂时不可写的插件实例。"""

            def save_data(
                self, key: str, value: Any, plugin_id: Optional[str] = None
            ) -> None:
                """始终抛出异常以验证历史保存失败隔离。"""
                raise RuntimeError("数据库暂时不可写")

        plugin = FailingHistoryPlugin()
        try:
            plugin.init_plugin({"enabled": True, "only_organize": False})
            data = {"title": "历史保存失败但识别成功.mkv"}
            plugin.recognize(FakeEvent(data))
            self.assertEqual(data["name"], "狂飙")
            self.assertEqual(data["episode"], 8)
            self.assertEqual(plugin._history_snapshot()["total_hits"], 1)
            self.assertEqual(plugin._cache_count(), 1)
            self.assertEqual(plugin._usage_snapshot()["call_count"], 1)
            self.assertEqual(plugin._usage_snapshot()["success_count"], 1)
            self.assertTrue(
                any("保存识别历史失败" in message for _l, message in self.fake_logger.messages)
            )
            self.assertTrue(
                any("保存 Token 用量统计失败" in message for _l, message in self.fake_logger.messages)
            )
        finally:
            plugin.stop_service()

    def test_clear_history_api_clears_records_but_preserves_usage_and_recognition_cache(self) -> None:
        """清理识别记录 API 清零命中列表与累计数，但保留 Token 统计、缓存和插件配置。"""
        self._init({"notify": True, "confidence_threshold": 0.5})
        self.next_result = self.make_result(
            "官方中文名", "2026", 1, 2, 0.93, self.token_cls(100, 20, 120)
        )
        event_data = {"title": "整理识别历史清理测试.S01E02.mkv"}
        self._invoke_from_module("app.chain.transfer.execution", FakeEvent(event_data))
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 1)
        self.assertEqual(self.plugin._cache_count(), 1)
        usage_before = self.plugin._usage_snapshot()
        config_before = {
            "enabled": self.plugin._enabled,
            "only_organize": self.plugin._only_organize,
            "prompt": self.plugin._prompt,
            "notify": self.plugin._notify,
        }

        apis = self.plugin.get_api()
        self.assertEqual(len(apis), 1)
        self.assertEqual(apis[0]["path"], "/clear_history")
        self.assertEqual(apis[0]["methods"], ["GET"])
        self.assertEqual(apis[0]["auth"], "bear")
        response = apis[0]["endpoint"]()

        self.assertTrue(response.success)
        self.assertIn("已清理 1 条识别记录", response.message)
        self.assertIn("Token 用量统计与识别缓存已保留", response.message)
        self.assertEqual(response.data, {"cleared_count": 1})
        self.assertEqual(self.plugin._history_snapshot(), {"total_hits": 0, "recent": []})
        self.assertEqual(
            FakePluginBase.data_store[self.plugin_module.HISTORY_DATA_KEY],
            {"total_hits": 0, "recent": []},
        )
        self.assertEqual(self.plugin._usage_snapshot(), usage_before)
        self.assertEqual(self.plugin._cache_count(), 1)
        self.assertEqual(
            {
                "enabled": self.plugin._enabled,
                "only_organize": self.plugin._only_organize,
                "prompt": self.plugin._prompt,
                "notify": self.plugin._notify,
            },
            config_before,
        )
        page_text = self._page_text(self.plugin.get_page())
        self.assertIn("暂无识别记录", page_text)
        self.assertIn("总 Token", page_text)
        self.assertIn("120", page_text)

    def test_clear_history_api_on_empty_history_is_idempotent(self) -> None:
        """没有识别记录时重复调用清理接口仍成功且只返回零清理数量。"""
        response = self.plugin.clear_history()
        self.assertTrue(response.success)
        self.assertEqual(response.data, {"cleared_count": 0})
        self.assertEqual(self.plugin._history_snapshot(), {"total_hits": 0, "recent": []})

    def test_clear_history_persistence_failure_keeps_in_memory_records(self) -> None:
        """持久化清理失败时 API 返回失败，并保留内存记录避免假装已经清理。"""
        self._init({"only_organize": False})
        self.plugin.recognize(FakeEvent({"title": "保留的识别记录.mkv"}))
        before = self.plugin._history_snapshot()
        usage_before = self.plugin._usage_snapshot()

        def fail_save(key: str, value: Any, plugin_id: Optional[str] = None) -> None:
            """模拟插件历史数据表暂时不可写。"""
            raise RuntimeError("database unavailable")

        self.plugin.save_data = fail_save
        response = self.plugin.clear_history()
        self.assertFalse(response.success)
        self.assertEqual(response.data, {"cleared_count": 0})
        self.assertIn("清理识别记录失败", response.message)
        self.assertEqual(self.plugin._history_snapshot(), before)
        self.assertEqual(self.plugin._usage_snapshot(), usage_before)
        self.assertTrue(
            any("清理识别记录失败" in text for _level, text in self.fake_logger.messages)
        )

    def test_form_defaults_are_valid_vuetify_json(self) -> None:
        """默认配置表单可序列化，包含启停、超时、置信度、通知开关、提示词与说明。"""
        form, defaults = self.plugin.get_form()
        serialized = json.dumps(form, ensure_ascii=False)
        for component in ('"VForm"', '"VSwitch"', '"VTextField"', '"VTextarea"'):
            self.assertIn(component, serialized)
        for model in (
            '"model": "enabled"',
            '"model": "timeout"',
            '"model": "confidence_threshold"',
            '"model": "notify"',
            '"model": "notify_success"',
            '"model": "notify_failure"',
            '"model": "only_organize"',
            '"model": "prompt"',
        ):
            self.assertIn(model, serialized)
        self.assertFalse(defaults["enabled"])
        self.assertEqual(defaults["timeout"], 120.0)
        self.assertEqual(defaults["confidence_threshold"], 0.6)
        self.assertEqual(defaults["prompt"], self.plugin_module.DEFAULT_PROMPT)
        self.assertFalse(defaults["notify"])
        self.assertTrue(defaults["notify_success"])
        self.assertFalse(defaults["notify_failure"])
        self.assertTrue(defaults["only_organize"])
        self.assertIn("MoviePilot 系统智能助手", serialized)
        self.assertIn("Token", serialized)
        self.assertIn("优先使用辅助识别", serialized)
        self.assertIn("仅在整理/入库流程中执行", serialized)
        self.assertIn("TMDB", serialized)

    def test_detail_page_has_clear_history_action_and_keeps_token_stats_visible(self) -> None:
        """详情页提供清理识别记录按钮并明确说明 Token 统计与识别缓存会保留。"""
        page = self.plugin.get_page()
        buttons: List[Dict[str, Any]] = []

        def walk(node: Any) -> None:
            """递归收集 JSON 页面节点中的 VBtn。"""
            if isinstance(node, dict):
                if node.get("component") == "VBtn":
                    buttons.append(node)
                for child in node.get("content") or []:
                    walk(child)
            elif isinstance(node, list):
                for child in node:
                    walk(child)

        walk(page)
        clear_buttons = [button for button in buttons if button.get("text") == "清理识别记录"]
        self.assertEqual(len(clear_buttons), 1)
        button = clear_buttons[0]
        self.assertEqual(button["props"]["color"], "error")
        self.assertEqual(button["props"]["variant"], "tonal")
        self.assertEqual(button["props"]["size"], "small")
        self.assertNotIn("block", button["props"])
        self.assertEqual(button["events"]["click"]["method"], "get")
        self.assertIn(
            "plugin/AgentRecognizeHelper/clear_history?apikey=",
            button["events"]["click"]["api"],
        )
        header_rows = [
            node
            for node in page[0]["content"]
            if isinstance(node, dict)
            and node.get("component") == "VRow"
            and "justify-space-between" in node.get("props", {}).get("class", "")
        ]
        self.assertEqual(len(header_rows), 1)
        header_children = header_rows[0]["content"]
        self.assertEqual(header_children[0]["content"][0]["text"], "最近识别记录")
        self.assertEqual(header_children[1]["content"][0]["component"], "VBtn")
        self.assertIs(header_children[1]["content"][0], button)
        captions = [
            node for node in page[0]["content"]
            if isinstance(node, dict)
            and node.get("component") == "div"
            and "text-caption" in node.get("props", {}).get("class", "")
        ]
        self.assertEqual(len(captions), 1)
        self.assertIn("均会保留", captions[0]["text"])
        text = self._page_text(page)
        self.assertIn("只清空最近识别记录和累计命中数", text)
        self.assertIn("Token 用量统计、识别缓存、插件配置与 MoviePilot 媒体库数据均会保留", text)
        self.assertIn("清理识别记录", text)
        self.assertIn("Token 用量与调用统计", text)

    def test_history_table_keeps_metadata_columns_on_single_line(self) -> None:
        """详情页表格固定元数据列宽并单行显示，标题、结果列均衡换行，Token 右对齐。"""
        self._init()
        data = {"title": "一个很长很长的原始文件名.S01E08.2160p.WEB-DL.mkv"}
        self.next_result = self.make_result(
            name="一个比较长的标准片名：副标题",
            confidence=0.91,
            usage=self.token_cls(1234, 56, 1290),
        )
        self.plugin.recognize(FakeEvent(data))
        page = self.plugin.get_page()
        tables = [
            node
            for node in page[0]["content"]
            if isinstance(node, dict) and node.get("component") == "VTable"
        ]
        self.assertEqual(len(tables), 1)
        table = tables[0]
        headers = table["content"][0]["content"][0]["content"]
        header_styles = [cell["props"]["style"] for cell in headers]
        self.assertIn("width: 188px", header_styles[0])
        self.assertIn("white-space: nowrap", header_styles[0])
        self.assertIn("width: 30%", header_styles[1])
        self.assertIn("width: 30%", header_styles[2])
        self.assertIn("width: 88px", header_styles[3])
        self.assertIn("text-align: center", header_styles[3])
        self.assertIn("width: 92px", header_styles[4])
        self.assertIn("text-align: right", header_styles[4])
        self.assertEqual(headers[4]["text"], "Token")
        self.assertIn("width: 112px", header_styles[5])
        self.assertIn("white-space: nowrap", header_styles[5])

        cells = table["content"][1]["content"][0]["content"]
        cell_styles = [cell["props"]["style"] for cell in cells]
        self.assertIn("white-space: nowrap", cell_styles[0])
        self.assertIn("white-space: normal", cell_styles[1])
        self.assertIn("overflow-wrap: anywhere", cell_styles[1])
        self.assertIn("white-space: normal", cell_styles[2])
        self.assertIn("white-space: nowrap", cell_styles[3])
        self.assertIn("text-align: center", cell_styles[3])
        self.assertIn("white-space: nowrap", cell_styles[4])
        self.assertIn("text-align: right", cell_styles[4])
        self.assertEqual(cells[4]["text"], "1,290")
        self.assertIn("white-space: nowrap", cell_styles[5])
        self.assertEqual(cells[5]["text"].startswith("AI · "), True)
        self.assertEqual(cells[1]["props"]["title"], data["title"])
        self.assertIn("一个比较长的标准片名", cells[2]["text"])

    def test_token_usage_and_call_statistics_accumulate_persist_and_render(self) -> None:
        """Token 与调用结果分类累计、缓存不重复计费、失败已消耗用量仍入账并可跨重载恢复。"""
        config = {"enabled": True, "only_organize": False}
        self.plugin.init_plugin(config)

        self.next_result = self.make_result(
            "狂飙", "2023", 1, 8, 0.93, self.token_cls(1234, 56, 1290)
        )
        self.plugin.recognize(FakeEvent({"title": "甲.S01E01.mkv"}))

        self.next_result = self.make_result(
            "三体", "2023", 1, 2, 0.90, self.token_cls(2000, 300, 2300)
        )
        self.plugin.recognize(FakeEvent({"title": "乙.S01E02.mkv"}))

        cached = {"title": "甲.S01E01.mkv"}
        self.plugin.recognize(FakeEvent(cached))
        self.assertEqual(cached["name"], "狂飙")

        self.next_result = self.make_result(
            "可能的片名", "2024", 1, 1, 0.40, self.token_cls(80, 10, 90)
        )
        rejected = {"title": "丙.S01E01.mkv"}
        self.plugin.recognize(FakeEvent(rejected))
        self.assertNotIn("name", rejected)

        self.next_error = self.error_cls(
            "模型返回内容无法解析：bad json", usage=self.token_cls(400, 25, 425)
        )
        failed = {"title": "丁.mkv"}
        self.plugin.recognize(FakeEvent(failed))
        self.assertNotIn("name", failed)

        stats = self.plugin._usage_snapshot()
        self.assertEqual(stats["call_count"], 4)
        self.assertEqual(stats["success_count"], 2)
        self.assertEqual(stats["rejected_count"], 1)
        self.assertEqual(stats["failed_count"], 1)
        self.assertEqual(stats["input_tokens"], 3714)
        self.assertEqual(stats["output_tokens"], 391)
        self.assertEqual(stats["total_tokens"], 4105)
        self.assertEqual(stats["last_input_tokens"], 400)
        self.assertEqual(stats["last_output_tokens"], 25)
        self.assertEqual(stats["last_total_tokens"], 425)
        self.assertEqual(stats["last_model"], "deepseek / deepseek-chat")
        self.assertTrue(stats["last_used_at"])
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.plugin._cache_count(), 2)
        self.assertEqual(
            FakePluginBase.data_store[self.plugin_module.USAGE_DATA_KEY], stats
        )

        history = self.plugin._history_snapshot()
        self.assertEqual(history["total_hits"], 3)
        self.assertEqual(history["recent"][0]["title"], "甲.S01E01.mkv")
        self.assertEqual(history["recent"][0]["source"], "缓存")
        self.assertEqual(history["recent"][0]["total_tokens"], 0)
        self.assertEqual(history["recent"][1]["total_tokens"], 2300)
        self.assertEqual(history["recent"][2]["total_tokens"], 1290)

        page_text = self._page_text(self.plugin.get_page())
        self.assertIn("Token 用量与调用统计", page_text)
        self.assertIn("4,105", page_text)
        self.assertIn("输入 3,714 · 输出 391", page_text)
        self.assertIn("成功 2 · 跳过 1 · 失败 1", page_text)
        self.assertIn("425", page_text)
        self.assertIn("2,300", page_text)
        self.assertIn("1,290", page_text)

        reloaded = self.plugin_cls()
        try:
            reloaded.init_plugin(config)
            self.assertEqual(reloaded._usage_snapshot(), stats)
            self.assertEqual(reloaded._history_snapshot()["total_hits"], 3)
            self.assertEqual(reloaded._cache_count(), 0)
        finally:
            reloaded.stop_service()

    def test_success_notification_contains_result_model_latency_and_tokens(self) -> None:
        """真实 AI 调用成功回填后发送通知；缓存命中不重复通知。"""
        self._init({"notify": True, "notify_success": True, "notify_failure": False})
        self.next_result = self.make_result(
            "狂飙", "2023", 1, 8, 0.93, self.token_cls(1234, 56, 1290)
        )
        title = "【站点】狂飙.S01E08.2160p.mkv"
        self.plugin.recognize(FakeEvent({"title": title}))
        self.assertEqual(len(FakePluginBase.notifications), 1)
        message = FakePluginBase.notifications[0]
        self.assertEqual(message["title"], "智能体辅助识别 · 识别成功")
        self.assertEqual(set(message), {"mtype", "title", "text"})
        self.assertEqual(message["mtype"], "插件")
        text = message["text"]
        self.assertIn("AI 识别成功并经 TMDB 校验，结果已回填给 MoviePilot。", text)
        self.assertIn(f"原始标题：{title}", text)
        self.assertIn("识别结果：狂飙 (2023) S01E08", text)
        self.assertIn("置信度：0.93", text)
        self.assertIn("模型：deepseek / deepseek-chat", text)
        self.assertRegex(text, r"耗时：\d+\.\d 秒")
        self.assertIn("Token：输入 1,234 / 输出 56 / 合计 1,290", text)

        self.plugin.recognize(FakeEvent({"title": title}))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(FakePluginBase.notifications), 1)
        self.assertEqual(self.plugin._usage_snapshot()["call_count"], 1)

    def test_notification_master_and_channel_switches_are_respected(self) -> None:
        """总开关关闭时不通知；只开启失败通知时成功不通知，失败才通知。"""
        self._init()
        self.next_result = self.make_result(usage=self.token_cls(10, 2, 12))
        self.plugin.recognize(FakeEvent({"title": "总开关关闭.mkv"}))
        self.assertEqual(FakePluginBase.notifications, [])

        self._init({"notify": True, "notify_success": False, "notify_failure": False})
        self.plugin.recognize(FakeEvent({"title": "两个渠道都关闭-success.mkv"}))
        self.next_error = self.error_cls("上游失败")
        self.plugin.recognize(FakeEvent({"title": "两个渠道都关闭-failure.mkv"}))
        self.assertEqual(FakePluginBase.notifications, [])

        self._init({"notify": True, "notify_success": False, "notify_failure": True})
        self.next_error = None
        self.next_result = self.make_result("成功片名", "2024", None, None, 0.95)
        success_event = {"title": "仅失败通知-成功.mkv"}
        self.plugin.recognize(FakeEvent(success_event))
        self.assertEqual(success_event["name"], "成功片名")
        self.assertEqual(FakePluginBase.notifications, [])
        self.next_error = self.error_cls("上游失败")
        self.plugin.recognize(FakeEvent({"title": "仅失败通知-失败.mkv"}))
        self.assertEqual(len(FakePluginBase.notifications), 1)
        self.assertEqual(
            FakePluginBase.notifications[0]["title"], "智能体辅助识别 · 识别失败"
        )

    def test_failure_and_low_confidence_notifications_are_throttled_and_include_tokens(self) -> None:
        """失败与低置信度通知含原因和 Token；同一失败五分钟内只通知一次但用量照常累计。"""
        self._init({"notify": True, "notify_success": False, "notify_failure": True})
        self.next_error = self.error_cls(
            "调用内置智能体超时（120 秒）", usage=self.token_cls(100, 20, 120)
        )
        first = {"title": "坏文件.mkv"}
        self.plugin.recognize(FakeEvent(first))
        self.plugin.recognize(FakeEvent(first))
        self.assertEqual(len(FakePluginBase.notifications), 1)
        failed_message = FakePluginBase.notifications[0]
        self.assertEqual(failed_message["title"], "智能体辅助识别 · 识别失败")
        self.assertIn("AI 识别失败，未回填给 MoviePilot。", failed_message["text"])
        self.assertIn("原始标题：坏文件.mkv", failed_message["text"])
        self.assertIn("原因：调用内置智能体超时（120 秒）", failed_message["text"])
        self.assertIn("模型：deepseek / deepseek-chat", failed_message["text"])
        self.assertIn("Token：输入 100 / 输出 20 / 合计 120", failed_message["text"])
        stats = self.plugin._usage_snapshot()
        self.assertEqual(stats["call_count"], 2)
        self.assertEqual(stats["failed_count"], 2)
        self.assertEqual(stats["total_tokens"], 240)

        self.plugin.recognize(FakeEvent({"title": "另一个坏文件.mkv"}))
        self.assertEqual(len(FakePluginBase.notifications), 2)

        self.next_error = None
        self.next_result = self.make_result(
            "猜测片名", "2024", 1, 2, 0.40, self.token_cls(50, 5, 55)
        )
        low = {"title": "低置信度文件.mkv"}
        self.plugin.recognize(FakeEvent(low))
        self.assertNotIn("name", low)
        self.assertEqual(len(FakePluginBase.notifications), 3)
        low_message = FakePluginBase.notifications[-1]
        self.assertEqual(low_message["title"], "智能体辅助识别 · 低置信度跳过")
        self.assertIn("置信度 0.40 低于阈值 0.60，未回填", low_message["text"])
        self.assertIn("猜测片名 (2024) S01E02", low_message["text"])
        self.assertIn("Token：输入 50 / 输出 5 / 合计 55", low_message["text"])
        stats = self.plugin._usage_snapshot()
        self.assertEqual(stats["call_count"], 4)
        self.assertEqual(stats["failed_count"], 3)
        self.assertEqual(stats["rejected_count"], 1)
        self.assertEqual(stats["input_tokens"], 350)
        self.assertEqual(stats["output_tokens"], 65)
        self.assertEqual(stats["total_tokens"], 415)

    def test_notification_delivery_failure_does_not_break_recognition(self) -> None:
        """通知渠道抛异常只记录警告，识别结果、Token 统计与历史均不受影响。"""
        self._init({"notify": True, "notify_success": True})
        self.next_result = self.make_result(
            "狂飙", "2023", 1, 8, 0.93, self.token_cls(20, 5, 25)
        )

        def broken_post_message(**kwargs: Any) -> None:
            """模拟 MoviePilot 通知渠道暂时不可用。"""
            raise RuntimeError("通知渠道不可用")

        self.plugin.post_message = broken_post_message
        data = {"title": "通知失败但识别成功.mkv"}
        self.plugin.recognize(FakeEvent(data))
        self.assertEqual(data["name"], "狂飙")
        self.assertEqual(self.plugin._usage_snapshot()["total_tokens"], 25)
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 1)
        self.assertTrue(
            any(
                level == "warning" and "发送通知失败" in message
                for level, message in self.fake_logger.messages
            )
        )

    def test_plugin_first_mode_blocks_ai_until_native_first_is_restored(self) -> None:
        """MoviePilot 开启插件优先时拒绝抢先调用 AI；关闭后无需重载即可恢复原生失败兜底。"""
        self.fake_settings.RECOGNIZE_PLUGIN_FIRST = True
        self._init(
            {
                "only_organize": True,
                "notify": True,
                "notify_success": True,
                "notify_failure": True,
            }
        )
        self.assertTrue(self.plugin.get_state())
        self.assertTrue(
            any(
                level == "warning"
                and "RECOGNIZE_PLUGIN_FIRST" in message
                and "不会抢先调用 AI" in message
                for level, message in self.fake_logger.messages
            )
        )
        data = {"title": "Pirates of the Caribbean 2003 2160p.mkv"}
        self._invoke_from_module("app.chain.transfer.execution", FakeEvent(data))
        self.assertEqual(data, {"title": "Pirates of the Caribbean 2003 2160p.mkv"})
        self.assertEqual(self.calls, [])
        self.assertEqual(self.plugin._cache_count(), 0)
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 0)
        self.assertEqual(self.plugin._usage_snapshot()["call_count"], 0)
        self.assertEqual(FakePluginBase.notifications, [])
        page_text = self._page_text(self.plugin.get_page())
        self.assertIn("检测到 MoviePilot 已开启“优先使用辅助识别”", page_text)
        self.assertIn("插件已暂停调用 AI", page_text)

        self.fake_settings.RECOGNIZE_PLUGIN_FIRST = False
        fallback = {"title": "原生识别失败后的兜底.mkv"}
        self._invoke_from_module("app.chain.transfer.execution", FakeEvent(fallback))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(fallback["name"], "狂飙")
        self.assertEqual(self.plugin._usage_snapshot()["call_count"], 1)
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 1)

    def test_plugin_first_setting_accepts_runtime_boolean_and_string_values(self) -> None:
        """运行时开关兼容布尔值与常见环境变量字符串写法。"""
        for value in (True, 1, "true", " TRUE ", "1", "yes", "on"):
            with self.subTest(value=value):
                self.fake_settings.RECOGNIZE_PLUGIN_FIRST = value
                self.assertTrue(self.plugin._plugin_first_enabled())
        for value in (False, 0, None, "", "false", "0", "off", "no"):
            with self.subTest(value=value):
                self.fake_settings.RECOGNIZE_PLUGIN_FIRST = value
                self.assertFalse(self.plugin._plugin_first_enabled())

    def test_only_organize_default_skips_subscription_and_search_flows(self) -> None:
        """默认开启仅整理范围：订阅等非整理链路零 AI 调用、零缓存命中、零统计和通知。"""
        self.plugin.init_plugin({"enabled": True})
        self.assertTrue(self.plugin._only_organize)
        self.plugin.post_message = lambda **kwargs: FakePluginBase.notifications.append(kwargs)
        for module_name in (
            "app.chain.subscribe.match",
            "app.chain.subscribe.create",
            "app.chain.search.result",
            "app.chain.torrents",
            "app.application.torrent.cache",
            "app.api.endpoints.media",
            "app.application.download.organization",
        ):
            with self.subTest(module=module_name):
                data = {"title": f"{module_name}.S01E01.mkv"}
                self._invoke_from_module(module_name, FakeEvent(data))
                self.assertEqual(data, {"title": f"{module_name}.S01E01.mkv"})
        self.assertEqual(self.calls, [])
        self.assertEqual(self.resolve_calls, [])
        self.assertEqual(self.plugin._cache_count(), 0)
        self.assertEqual(self.plugin._usage_snapshot()["call_count"], 0)
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 0)
        self.assertEqual(FakePluginBase.notifications, [])

    def test_only_organize_default_allows_transfer_call_stack(self) -> None:
        """整理链 execution/filter/retry 及 application.transfer 调用栈允许执行 AI 与 TMDB 校验。"""
        self.plugin.init_plugin({"enabled": True})
        for index, module_name in enumerate(
            (
                "app.chain.transfer.execution",
                "app.chain.transfer.filter",
                "app.chain.transfer.retry",
                "app.application.transfer.workflow",
            ),
            start=1,
        ):
            with self.subTest(module=module_name):
                data = {"title": f"整理文件{index}.S01E0{index}.mkv"}
                self._invoke_from_module(module_name, FakeEvent(data))
                self.assertEqual(data["name"], "狂飙")
                self.assertEqual(data["episode"], 8)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(len(self.resolve_calls), 4)
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 4)

    def test_only_organize_can_be_disabled_for_global_recognition_flows(self) -> None:
        """用户主动关闭仅整理范围后，非整理调用栈的影视辅助识别也可执行。"""
        self.plugin.init_plugin({"enabled": True, "only_organize": False})
        self.assertFalse(self.plugin._only_organize)
        data = {"title": "搜索结果识别.S01E01.mkv"}
        self._invoke_from_module("app.chain.search.result", FakeEvent(data))
        self.assertEqual(data["name"], "狂飙")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.resolve_calls), 1)

    def test_tmdb_resolved_title_year_and_id_written_to_event_history_notification(self) -> None:
        """AI 候选经 TMDB 校验后回填中文名、年份、TMDB ID，并进入历史、缓存和成功通知。"""
        self._init(
            {
                "only_organize": True,
                "notify": True,
                "notify_success": True,
                "notify_failure": True,
            }
        )
        raw_candidate = self.make_result(
            "Bu Mu Fu Hua Shou Ben Xin", "2026", 1, 2, 0.93, self.token_cls(1234, 56, 1290)
        )
        self.next_result = raw_candidate
        seen: List[Any] = []

        def fake_resolve(candidate: Any) -> Any:
            """模拟 TMDB 校验返回官方中文名与真实 TMDB ID。"""
            seen.append(candidate)
            return replace(
                candidate,
                name="不慕浮华守本心",
                year="2026",
                media_type="tv",
                english_name="The Proud Name",
                tmdb_id=987654,
            )

        self.plugin_module.resolve_with_tmdb = fake_resolve
        title = "Bu Mu Fu Hua Shou Ben Xin 2026 S01E02 720p WEB-DL H265.mkv"
        data = {"title": title}
        self._invoke_from_module("app.chain.transfer.execution", FakeEvent(data))
        self.assertEqual(data["name"], "不慕浮华守本心")
        self.assertEqual(data["year"], "2026")
        self.assertEqual(data["season"], 1)
        self.assertEqual(data["episode"], 2)
        self.assertEqual(data["tmdb_id"], 987654)
        self.assertEqual(data["source_plugin"], "AgentRecognizeHelper")
        self.assertEqual(seen, [raw_candidate])

        history = self.plugin._history_snapshot()
        self.assertEqual(history["total_hits"], 1)
        self.assertEqual(history["recent"][0]["result"], "不慕浮华守本心 (2026) S01E02 TMDB:987654")
        usage = self.plugin._usage_snapshot()
        self.assertEqual(usage["call_count"], 1)
        self.assertEqual(usage["success_count"], 1)
        self.assertEqual(usage["total_tokens"], 1290)

        self.assertEqual(len(FakePluginBase.notifications), 1)
        message = FakePluginBase.notifications[0]
        self.assertEqual(message["title"], "智能体辅助识别 · 识别成功")
        self.assertIn("AI 识别成功并经 TMDB 校验，结果已回填给 MoviePilot。", message["text"])
        self.assertIn("识别结果：不慕浮华守本心 (2026) S01E02 TMDB:987654", message["text"])
        self.assertIn("TMDB ID：987654", message["text"])
        page_text = self._page_text(self.plugin.get_page())
        self.assertIn("不慕浮华守本心 (2026) S01E02 TMDB:987654", page_text)
        self.assertIn("仅在整理/入库流程执行", page_text)

        # 同一原始文件名再次触发时命中缓存：复用已校验中文名与 TMDB ID，不再调用模型或 TMDB。
        cached = {"title": title}
        self._invoke_from_module("app.chain.transfer.execution", FakeEvent(cached))
        self.assertEqual(cached["name"], "不慕浮华守本心")
        self.assertEqual(cached["tmdb_id"], 987654)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(FakePluginBase.notifications), 1)
        self.assertEqual(self.plugin._usage_snapshot()["call_count"], 1)
        self.assertEqual(self.plugin._usage_snapshot()["success_count"], 1)

    def test_tmdb_verification_failure_does_not_write_event_and_reports_failure(self) -> None:
        """AI 有候选但 TMDB 未验证时不回填，计入失败调用、保留错误并可发失败通知。"""
        self._init({"notify": True, "notify_success": False, "notify_failure": True})
        self.next_result = self.make_result(
            "模型猜的片名", "2026", 1, 2, 0.90, self.token_cls(200, 20, 220)
        )

        def reject(candidate: Any) -> Any:
            """模拟 TMDB 找不到可信候选。"""
            raise self.plugin_module.TMDBMatchError("TMDB 未验证到匹配条目")

        self.plugin_module.resolve_with_tmdb = reject
        data = {"title": "无法验证的文件.S01E02.mkv"}
        self.plugin.recognize(FakeEvent(data))
        self.assertEqual(data, {"title": "无法验证的文件.S01E02.mkv"})
        self.assertEqual(self.plugin._cache_count(), 0)
        self.assertEqual(self.plugin._history_snapshot()["total_hits"], 0)
        usage = self.plugin._usage_snapshot()
        self.assertEqual(usage["call_count"], 1)
        self.assertEqual(usage["failed_count"], 1)
        self.assertEqual(usage["success_count"], 0)
        self.assertEqual(usage["total_tokens"], 220)
        self.assertIsNotNone(self.plugin._last_error)
        assert self.plugin._last_error is not None
        self.assertIn("未通过 TMDB 校验", self.plugin._last_error["message"])
        self.assertEqual(len(FakePluginBase.notifications), 1)
        message = FakePluginBase.notifications[0]
        self.assertEqual(message["title"], "智能体辅助识别 · 识别失败")
        self.assertIn("TMDB 未验证到匹配条目", message["text"])
        self.assertIn("Token：输入 200 / 输出 20 / 合计 220", message["text"])
        self.assertTrue(
            any("TMDB 校验失败" in text for _level, text in self.fake_logger.messages)
        )

    def test_unexpected_tmdb_exception_is_isolated(self) -> None:
        """TMDB 校验出现非预期异常时只记录失败，不向事件总线抛出异常。"""
        self._init()
        self.next_result = self.make_result(
            "某片", "2026", 1, 1, 0.9, self.token_cls(300, 30, 330)
        )

        def explode(candidate: Any) -> Any:
            """模拟校验器内部异常。"""
            raise RuntimeError("unexpected tmdb bug")

        self.plugin_module.resolve_with_tmdb = explode
        data = {"title": "校验异常文件.S01E01.mkv"}
        self.plugin.recognize(FakeEvent(data))
        self.assertEqual(data, {"title": "校验异常文件.S01E01.mkv"})
        self.assertEqual(self.plugin._usage_snapshot()["failed_count"], 1)
        self.assertEqual(self.plugin._usage_snapshot()["total_tokens"], 330)
        self.assertIsNotNone(self.plugin._last_error)
        assert self.plugin._last_error is not None
        self.assertIn("TMDB 校验过程发生异常", self.plugin._last_error["message"])
        self.assertIn("unexpected tmdb bug", self.plugin._last_error["message"])

    def test_page_reports_disabled_state_and_missing_model_warning(self) -> None:
        """未启用时显示停用提示；模型未配置时显示警告但仍安全返回页面。"""
        text = self._page_text(self.plugin.get_page())
        self.assertIn("插件未启用", text)
        self.assertIn("暂无识别记录", text)

        self.fake_settings.LLM_MODEL = ""
        self.fake_settings.LLM_PROVIDER = ""
        self._init()
        self.assertTrue(self.plugin.get_state())
        text = self._page_text(self.plugin.get_page())
        self.assertIn("尚未检测到内置智能助手模型配置", text)
        self.assertTrue(
            any("未检测到内置智能助手模型配置" in message for _l, message in self.fake_logger.messages)
        )

    def test_class_attributes_match_v3_package_metadata(self) -> None:
        """类名、目录名、版本、名称、描述、图标、作者与 V3 包索引保持一致。"""
        package = json.loads(PACKAGE_FILE.read_text(encoding="utf-8"))
        self.assertIn(self.plugin_cls.__name__, package)
        entry = package[self.plugin_cls.__name__]
        self.assertEqual(self.plugin_cls.__name__.lower(), "agentrecognizehelper")
        self.assertEqual(entry["name"], self.plugin_cls.plugin_name)
        self.assertEqual(entry["description"], self.plugin_cls.plugin_desc)
        self.assertEqual(entry["version"], self.plugin_cls.plugin_version)
        self.assertEqual(entry["icon"], self.plugin_cls.plugin_icon)
        self.assertEqual(entry["author"], self.plugin_cls.plugin_author)
        self.assertEqual(entry["level"], self.plugin_cls.auth_level)
        self.assertIn("v" + self.plugin_cls.plugin_version, entry["history"])
        self.assertTrue(entry["system_version"].startswith(">=3."))


if __name__ == "__main__":
    unittest.main()
