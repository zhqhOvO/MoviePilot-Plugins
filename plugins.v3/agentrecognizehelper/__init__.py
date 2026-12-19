"""
MoviePilot V3 智能体辅助识别插件。

当 MoviePilot 原生识别无法确定媒体时，本插件把原始文件名交给系统内置智能助手
所配置的 LLM 解析，校验模型返回的片名、年份、季号和集号后写回 NameRecognize
链式事件，由宿主继续匹配元数据。插件不保存 API Key，也不直接操作文件。
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import MutableMapping
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.plugins import _PluginBase
from app.schemas.types import ChainEventType
from app.sdk.config import settings
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger

from .recognizer import (
    AIRecognitionError,
    AIRecognitionResult,
    DEFAULT_PROMPT,
    recognize_filename,
)

# 详情页保留的最近命中记录数量。
MAX_RECENT_HITS = 30
# 内存识别缓存最多保存的成功结果数。
MAX_CACHE_ENTRIES = 500
# 成功结果的内存缓存时长：24 小时；失败结果不缓存。
CACHE_TTL_SECONDS = 24 * 60 * 60
# 单次模型调用超时配置的默认值与上下限，单位为秒。
DEFAULT_TIMEOUT_SECONDS = 120.0
MIN_TIMEOUT_SECONDS = 10.0
MAX_TIMEOUT_SECONDS = 300.0
# 置信度阈值默认值与上下限；设为 0 表示不按置信度过滤。
DEFAULT_CONFIDENCE_THRESHOLD = 0.6
# 插件数据表中保存识别历史的键名。
HISTORY_DATA_KEY = "ai_recognition_history"
# 详情页表格：长文本列允许换行，元数据列保持单行并与首行对齐。
_TABLE_WRAP_CELL_STYLE = (
    "white-space: normal; overflow-wrap: anywhere; word-break: break-word; "
    "vertical-align: top; line-height: 1.55;"
)
_TABLE_NOWRAP_CELL_STYLE = (
    "white-space: nowrap; vertical-align: top; line-height: 1.55; "
    "font-variant-numeric: tabular-nums;"
)


class AgentRecognizeHelper(_PluginBase):
    """调用 MoviePilot 内置智能助手模型辅助识别原生解析失败的影视文件名。"""

    plugin_name = "智能体辅助识别"
    plugin_desc = (
        "在整理识别阶段直接调用 MoviePilot 内置智能助手所配置的 LLM，"
        "解析原生无法识别的文件名并回填片名、年份、季集。"
    )
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "1.0.1"
    plugin_author = "zhqhOvO"
    author_url = "https://github.com/zhqhOvO"
    plugin_config_prefix = "agentrecognizehelper_"
    plugin_order = 41
    auth_level = 1

    _enabled: bool = False
    _timeout: float = DEFAULT_TIMEOUT_SECONDS
    _confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD
    _prompt: str = DEFAULT_PROMPT
    _cache: Optional[Dict[str, Dict[str, Any]]] = None
    _cache_lock: Any = None
    _history: Optional[Dict[str, Any]] = None
    _history_lock: Any = None
    _last_error: Optional[Dict[str, str]] = None

    def init_plugin(self, config: Optional[Dict[str, Any]] = None) -> None:
        """读取配置、重置本次运行的缓存并同步名称识别事件处理器状态。"""
        config = config or {}
        self.stop_service()
        self._enabled = bool(config.get("enabled"))
        self._timeout = min(
            MAX_TIMEOUT_SECONDS,
            max(
                MIN_TIMEOUT_SECONDS,
                self._to_float(config.get("timeout"), DEFAULT_TIMEOUT_SECONDS),
            ),
        )
        self._confidence_threshold = min(
            1.0,
            max(
                0.0,
                self._to_float(
                    config.get("confidence_threshold"),
                    DEFAULT_CONFIDENCE_THRESHOLD,
                ),
            ),
        )
        prompt = str(config.get("prompt") or "").strip()
        self._prompt = prompt or DEFAULT_PROMPT
        self._cache = {}
        self._cache_lock = threading.Lock()
        self._history_lock = threading.Lock()
        self._history = self._load_history()
        self._last_error = None

        try:
            # 动态注册绑定方法；重复初始化使用同一事件标识，不会产生重复处理器。
            eventmanager.register(ChainEventType.NameRecognize)(self.recognize)
            if self._enabled:
                eventmanager.enable_event_handler(self.recognize)
            else:
                eventmanager.disable_event_handler(self.recognize)
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] 注册名称识别事件失败：{exc}")
            self._enabled = False
            return

        if self._enabled:
            model_label = self._model_label()
            if model_label:
                logger.info(
                    f"[{self.plugin_name}] 已启用：使用 MoviePilot 内置智能助手模型 "
                    f"{model_label}，超时 {self._timeout:g} 秒，"
                    f"最低置信度 {self._confidence_threshold:.2f}"
                )
            else:
                logger.warning(
                    f"[{self.plugin_name}] 已启用，但未检测到内置智能助手模型配置"
                    "（LLM_PROVIDER / LLM_MODEL），调用时可能失败，请先完成系统智能助手设置"
                )

    def get_state(self) -> bool:
        """返回插件是否处于启用状态。"""
        return bool(self._enabled)

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        """本插件不需要远程命令，返回空列表。"""
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        """本插件不暴露额外后端接口，返回空列表。"""
        return []

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """返回 Vuetify JSON 配置表单以及首次打开时的默认配置。"""
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [
                                    {
                                        "component": "VAlert",
                                        "props": {
                                            "type": "info",
                                            "variant": "tonal",
                                            "text": (
                                                "本插件直接使用 MoviePilot 系统智能助手已配置的 "
                                                "Provider、模型、API Key、Base URL 与代理，"
                                                "不需要在插件里重复填写模型密钥。"
                                                "只有原生识别失败（或系统开启识别插件优先）时才会调用；"
                                                "每次调用会消耗该模型的额度，且 AI 结果可能出错，"
                                                "请结合置信度和命中记录观察。"
                                            ),
                                        },
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "enabled",
                                            "label": "启用智能体辅助识别",
                                            "hint": "开启后监听影视名称辅助识别链式事件",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "timeout",
                                            "label": "单次调用超时（秒）",
                                            "type": "number",
                                            "min": MIN_TIMEOUT_SECONDS,
                                            "max": MAX_TIMEOUT_SECONDS,
                                            "step": 1,
                                            "hint": "默认 120 秒，允许 10-300 秒",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "confidence_threshold",
                                            "label": "最低置信度（0-1）",
                                            "type": "number",
                                            "min": 0,
                                            "max": 1,
                                            "step": 0.05,
                                            "hint": "默认 0.6；低于阈值不回填，填 0 表示不过滤",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [
                                    {
                                        "component": "VTextarea",
                                        "props": {
                                            "model": "prompt",
                                            "label": "智能体识别提示词",
                                            "rows": 14,
                                            "auto-grow": True,
                                            "clearable": True,
                                            "persistent-hint": True,
                                            "hint": (
                                                "默认提示词要求模型只返回包含 name、year、season、"
                                                "episode、confidence 的 JSON。一般无需修改；"
                                                "清空保存会恢复默认提示词。"
                                            ),
                                        },
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [
                                    {
                                        "component": "VAlert",
                                        "props": {
                                            "type": "info",
                                            "variant": "tonal",
                                            "text": (
                                                "使用前请先在 MoviePilot 系统设置中配置并确认"
                                                "内置智能助手可以正常对话。插件不会调用外部搜索、"
                                                "不会执行模型给出的指令，也不会改名、移动或删除文件；"
                                                "它只解析模型返回的识别要素并交给宿主重新匹配元数据。"
                                            ),
                                        },
                                    }
                                ],
                            }
                        ],
                    },
                ],
            }
        ], {
            "enabled": False,
            "timeout": DEFAULT_TIMEOUT_SECONDS,
            "confidence_threshold": DEFAULT_CONFIDENCE_THRESHOLD,
            "prompt": DEFAULT_PROMPT,
        }

    def get_page(self) -> List[Dict[str, Any]]:
        """返回插件详情页，展示模型状态、缓存统计、最近错误和识别记录。"""
        content: List[Dict[str, Any]] = [
            {
                "component": "h2",
                "props": {"class": "text-h5 mb-3"},
                "text": self.plugin_name,
            }
        ]
        history = self._history_snapshot()
        total_hits = int(history.get("total_hits") or 0)
        cache_count = self._cache_count()
        model_label = self._model_label()

        if not self._enabled:
            content.append(
                {
                    "component": "VAlert",
                    "props": {
                        "type": "info",
                        "variant": "tonal",
                        "text": "插件未启用。开启后将调用 MoviePilot 内置智能助手模型辅助识别。",
                    },
                }
            )
        elif not model_label:
            content.append(
                {
                    "component": "VAlert",
                    "props": {
                        "type": "warning",
                        "variant": "tonal",
                        "text": (
                            "插件已启用，但尚未检测到内置智能助手模型配置"
                            "（LLM_PROVIDER / LLM_MODEL）。请先到系统设置配置智能助手模型。"
                        ),
                    },
                }
            )
        else:
            content.append(
                {
                    "component": "VAlert",
                    "props": {
                        "type": "success",
                        "variant": "tonal",
                        "text": (
                            f"运行中：使用内置智能助手模型 {model_label}；"
                            f"内存缓存 {cache_count} 条成功结果；累计识别命中 {total_hits} 次。"
                        ),
                    },
                }
            )

        last_error = self._error_snapshot()
        if last_error:
            content.append(
                {
                    "component": "VAlert",
                    "props": {
                        "type": "warning",
                        "variant": "tonal",
                        "class": "mt-2",
                        "text": (
                            f"最近一次失败（{last_error.get('time', '')}）："
                            f"{last_error.get('title', '')} — {last_error.get('message', '')}"
                        ),
                    },
                }
            )

        recent = history.get("recent") or []
        if recent:
            content.append(
                {
                    "component": "h3",
                    "props": {"class": "text-h6 mt-4 mb-2"},
                    "text": "最近识别记录",
                }
            )
            rows: List[Dict[str, Any]] = []
            for entry in recent:
                time_text = str(entry.get("time") or "")
                title_text = str(entry.get("title") or "")
                result_text = str(entry.get("result") or "")
                confidence_text = str(entry.get("confidence") or "")
                source_text = str(entry.get("source") or "")
                rows.append(
                    {
                        "component": "tr",
                        "content": [
                            {
                                "component": "td",
                                "props": {"style": _TABLE_NOWRAP_CELL_STYLE},
                                "text": time_text,
                            },
                            {
                                "component": "td",
                                "props": {
                                    "style": _TABLE_WRAP_CELL_STYLE,
                                    "title": title_text,
                                },
                                "text": title_text,
                            },
                            {
                                "component": "td",
                                "props": {
                                    "style": _TABLE_WRAP_CELL_STYLE,
                                    "title": result_text,
                                },
                                "text": result_text,
                            },
                            {
                                "component": "td",
                                "props": {
                                    "style": _TABLE_NOWRAP_CELL_STYLE
                                    + " text-align: center;"
                                },
                                "text": confidence_text,
                            },
                            {
                                "component": "td",
                                "props": {"style": _TABLE_NOWRAP_CELL_STYLE},
                                "text": source_text,
                            },
                        ],
                    }
                )
            header_specs = (
                ("时间", "width: 188px; white-space: nowrap;"),
                ("原始标题", "width: 34%;"),
                ("识别结果", "width: 34%;"),
                (
                    "置信度",
                    "width: 88px; white-space: nowrap; text-align: center;",
                ),
                ("来源", "width: 112px; white-space: nowrap;"),
            )
            content.append(
                {
                    "component": "VTable",
                    "props": {"density": "compact", "hover": True},
                    "content": [
                        {
                            "component": "thead",
                            "content": [
                                {
                                    "component": "tr",
                                    "content": [
                                        {
                                            "component": "th",
                                            "props": {"style": style},
                                            "text": title,
                                        }
                                        for title, style in header_specs
                                    ],
                                }
                            ],
                        },
                        {"component": "tbody", "content": rows},
                    ],
                }
            )
        else:
            content.append(
                {
                    "component": "VAlert",
                    "props": {
                        "type": "info",
                        "variant": "tonal",
                        "class": "mt-3",
                        "text": "暂无识别记录。成功回填后这里最多保留最近 30 条结果。",
                    },
                }
            )
        return [{"component": "div", "props": {"class": "pa-4"}, "content": content}]

    def stop_service(self) -> None:
        """禁用名称识别事件处理器并标记插件停止，保留已持久化的历史。"""
        try:
            eventmanager.disable_event_handler(self.recognize)
        except Exception as exc:
            logger.debug(f"[{self.plugin_name}] 禁用识别事件处理器失败：{exc}")
        self._enabled = False

    def recognize(self, event: Optional[Event] = None) -> None:
        """监听名称识别事件，调用内置智能体并将校验后的识别要素写回事件。"""
        if not self._enabled or event is None:
            return
        event_data = getattr(event, "event_data", None)
        if not isinstance(event_data, MutableMapping):
            return
        # 与其他识别增强插件互不覆盖：已有处理结果时不重复消耗模型额度。
        if event_data.get("source_plugin") or event_data.get("name"):
            return
        raw_title = event_data.get("title")
        if not isinstance(raw_title, str):
            return
        title = raw_title.strip()
        if not title:
            return

        cache_key = f"{self._model_cache_key()}\n{title}"
        result = self._cache_get(cache_key)
        elapsed = 0.0
        from_cache = result is not None
        if result is None:
            started = time.monotonic()
            try:
                result = recognize_filename(
                    filename=title,
                    prompt=self._prompt,
                    timeout_seconds=self._timeout,
                )
            except AIRecognitionError as exc:
                self._set_error(title, str(exc))
                logger.warning(f"[{self.plugin_name}] AI 识别失败：{title} - {exc}")
                return
            except Exception as exc:
                message = f"调用内置智能体时发生未预期异常：{exc}"
                self._set_error(title, message)
                logger.warning(f"[{self.plugin_name}] {title} - {message}")
                return
            elapsed = max(0.0, time.monotonic() - started)
            if result.confidence + 1e-9 < self._confidence_threshold:
                logger.info(
                    f"[{self.plugin_name}] 置信度 {result.confidence:.2f} 低于阈值 "
                    f"{self._confidence_threshold:.2f}，放弃回填："
                    f"{title} -> {result.summary()}"
                )
                return
            self._cache_put(cache_key, result)

        event_data["name"] = result.name
        event_data["year"] = result.year
        event_data["season"] = result.season
        event_data["episode"] = result.episode
        event_data["source_plugin"] = self.__class__.__name__
        self._last_error = None
        if from_cache:
            source = "缓存"
            logger.info(
                f"[{self.plugin_name}] 命中识别缓存：{title} -> "
                f"{result.summary()}（置信度 {result.confidence:.2f}）"
            )
        else:
            source = f"AI · {elapsed:.1f}s"
            logger.info(
                f"[{self.plugin_name}] AI 识别成功：{title} -> "
                f"{result.summary()}（置信度 {result.confidence:.2f}，"
                f"耗时 {elapsed:.1f} 秒）"
            )
        self._record_hit(title, result, source)

    @staticmethod
    def _to_float(value: Any, default: float) -> float:
        """把配置值转换为有限浮点数，空值或无效值返回默认值。"""
        if value is None or value == "":
            return default
        try:
            number = float(value)
        except (TypeError, ValueError):
            return default
        return number if math.isfinite(number) else default

    @staticmethod
    def _truncate(text: str, limit: int) -> str:
        """截断过长的标题、错误或模型文本，避免详情页被单条内容撑开。"""
        value = str(text or "")
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 1)] + "…"

    @staticmethod
    def _model_label() -> str:
        """读取当前内置智能助手模型标识，仅用于展示和缓存隔离，不读取密钥。"""
        provider = str(getattr(settings, "LLM_PROVIDER", "") or "").strip()
        model = str(getattr(settings, "LLM_MODEL", "") or "").strip()
        if provider and model:
            return f"{provider} / {model}"
        return model or provider

    @classmethod
    def _model_cache_key(cls) -> str:
        """生成包含当前 Provider 与模型 ID 的缓存命名空间。"""
        provider = str(getattr(settings, "LLM_PROVIDER", "") or "").strip().casefold()
        model = str(getattr(settings, "LLM_MODEL", "") or "").strip().casefold()
        return f"{provider}|{model}"

    def _purge_expired_cache_locked(self, now: float) -> None:
        """在已持有缓存锁时移除超过 24 小时的结果。"""
        cache = self._cache
        if not cache:
            return
        expired = [
            key for key, entry in cache.items() if float(entry.get("expires_at") or 0) <= now
        ]
        for key in expired:
            cache.pop(key, None)

    def _cache_get(self, key: str) -> Optional[AIRecognitionResult]:
        """读取未过期的成功识别结果，过期或不存在时返回空值。"""
        lock = self._cache_lock
        cache = self._cache
        if lock is None or cache is None:
            return None
        with lock:
            now = time.monotonic()
            self._purge_expired_cache_locked(now)
            entry = cache.get(key)
            if not entry:
                return None
            result = entry.get("result")
            return result if isinstance(result, AIRecognitionResult) else None

    def _cache_put(self, key: str, result: AIRecognitionResult) -> None:
        """写入成功结果；达到上限时先清理过期项，再淘汰最早写入的缓存。"""
        lock = self._cache_lock
        cache = self._cache
        if lock is None or cache is None:
            return
        with lock:
            now = time.monotonic()
            self._purge_expired_cache_locked(now)
            if key not in cache and len(cache) >= MAX_CACHE_ENTRIES:
                oldest = min(
                    cache,
                    key=lambda item: float(cache[item].get("stored_at") or 0),
                )
                cache.pop(oldest, None)
            cache[key] = {
                "result": result,
                "stored_at": now,
                "expires_at": now + CACHE_TTL_SECONDS,
            }

    def _cache_count(self) -> int:
        """清理过期项后返回当前内存缓存中的成功结果数量。"""
        lock = self._cache_lock
        cache = self._cache
        if lock is None or cache is None:
            return 0
        with lock:
            self._purge_expired_cache_locked(time.monotonic())
            return len(cache)

    def _set_error(self, title: str, message: str) -> None:
        """记录最近一次调用失败，供详情页展示；不包含任何模型密钥。"""
        self._last_error = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "title": self._truncate(title, 120),
            "message": self._truncate(message, 300),
        }

    def _error_snapshot(self) -> Optional[Dict[str, str]]:
        """返回最近一次失败的副本，避免页面读取时与识别线程共享可变对象。"""
        return dict(self._last_error) if self._last_error else None

    def _load_history(self) -> Dict[str, Any]:
        """从插件数据存储加载历史，数据缺失或损坏时回退为空历史。"""
        default: Dict[str, Any] = {"total_hits": 0, "recent": []}
        try:
            stored = self.get_data(HISTORY_DATA_KEY)
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] 读取识别历史失败：{exc}")
            return default
        if not isinstance(stored, dict):
            return default
        recent_raw = stored.get("recent")
        recent: List[Dict[str, str]] = []
        if isinstance(recent_raw, list):
            for item in recent_raw[:MAX_RECENT_HITS]:
                if not isinstance(item, dict):
                    continue
                recent.append(
                    {
                        "time": str(item.get("time") or ""),
                        "title": str(item.get("title") or ""),
                        "result": str(item.get("result") or ""),
                        "confidence": str(item.get("confidence") or ""),
                        "source": str(item.get("source") or ""),
                    }
                )
        try:
            total_hits = int(stored.get("total_hits") or 0)
        except (TypeError, ValueError):
            total_hits = len(recent)
        return {"total_hits": max(total_hits, len(recent)), "recent": recent}

    def _history_snapshot(self) -> Dict[str, Any]:
        """在锁保护下返回历史数据的副本，供详情页安全读取。"""
        lock = self._history_lock
        if lock is None:
            history = self._history or {"total_hits": 0, "recent": []}
            return {
                "total_hits": int(history.get("total_hits") or 0),
                "recent": [dict(item) for item in history.get("recent") or []],
            }
        with lock:
            history = self._history or {"total_hits": 0, "recent": []}
            return {
                "total_hits": int(history.get("total_hits") or 0),
                "recent": [dict(item) for item in history.get("recent") or []],
            }

    def _record_hit(
        self, raw_title: str, result: AIRecognitionResult, source: str
    ) -> None:
        """把一次成功回填追加到内存和持久化历史，保存失败不影响识别结果。"""
        entry = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "title": self._truncate(raw_title, 160),
            "result": result.summary(),
            "confidence": f"{result.confidence:.2f}",
            "source": source,
        }
        lock = self._history_lock
        if lock is None:
            return
        with lock:
            history = self._history or {"total_hits": 0, "recent": []}
            recent = [dict(item) for item in history.get("recent") or []]
            recent.insert(0, entry)
            updated = {
                "total_hits": int(history.get("total_hits") or 0) + 1,
                "recent": recent[:MAX_RECENT_HITS],
            }
            self._history = updated
            try:
                self.save_data(HISTORY_DATA_KEY, updated)
            except Exception as exc:
                logger.warning(f"[{self.plugin_name}] 保存识别历史失败：{exc}")
