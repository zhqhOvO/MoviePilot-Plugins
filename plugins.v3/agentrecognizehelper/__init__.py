"""
MoviePilot V3 智能体辅助识别插件。

当 MoviePilot 原生识别无法确定媒体时，本插件把原始文件名交给系统内置智能助手
所配置的 LLM 解析，校验模型返回的片名、年份、季号和集号后写回 NameRecognize
链式事件，由宿主继续匹配元数据。插件不保存 API Key，也不直接操作文件。
"""

from __future__ import annotations

import math
import sys
import threading
import time
from collections.abc import MutableMapping
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.plugins import _PluginBase
from app.schemas import Response
from app.schemas.types import ChainEventType, MessageType
from app.sdk.config import settings
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger

from .recognizer import (
    AIRecognitionError,
    AIRecognitionResult,
    DEFAULT_PROMPT,
    TokenUsage,
    recognize_filename,
)
from .tmdb_matcher import TMDBMatchError, resolve_with_tmdb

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
# 插件数据表中保存累计 Token 用量与调用统计的键名。
USAGE_DATA_KEY = "ai_token_usage"
# 同一文件同一失败原因的通知节流间隔，单位为秒。
FAILURE_NOTIFY_INTERVAL_SECONDS = 300.0
# NameRecognize 事件载荷只有 title；通过调用栈识别 MoviePilot 整理/入库链路。
_ORGANIZE_CALLER_PREFIXES = ("app.chain.transfer", "app.application.transfer")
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
        "仅在整理/入库流程调用 MoviePilot 内置智能助手所配置的 LLM 解析原生无法识别的文件名，"
        "并经内置 TMDB 校验后回填官方中文名、年份、TMDB ID 与季集；"
        "支持 Token 用量统计与识别通知。"
    )
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "1.2.2"
    plugin_author = "zhqhOvO"
    author_url = "https://github.com/zhqhOvO"
    plugin_config_prefix = "agentrecognizehelper_"
    plugin_order = 41
    auth_level = 1

    _enabled: bool = False
    _only_organize: bool = True
    _timeout: float = DEFAULT_TIMEOUT_SECONDS
    _confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD
    _prompt: str = DEFAULT_PROMPT
    _cache: Optional[Dict[str, Dict[str, Any]]] = None
    _cache_lock: Any = None
    _history: Optional[Dict[str, Any]] = None
    _history_lock: Any = None
    _last_error: Optional[Dict[str, str]] = None
    _notify: bool = False
    _notify_on_success: bool = True
    _notify_on_failure: bool = False
    _usage_stats: Optional[Dict[str, Any]] = None
    _usage_lock: Any = None
    _failure_notify_lock: Any = None
    _failure_notify_times: Optional[Dict[str, float]] = None

    def init_plugin(self, config: Optional[Dict[str, Any]] = None) -> None:
        """读取配置、重置本次运行的缓存并同步名称识别事件处理器状态。"""
        config = config or {}
        self.stop_service()
        self._enabled = bool(config.get("enabled"))
        self._only_organize = bool(config.get("only_organize", True))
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
        self._notify = bool(config.get("notify"))
        self._notify_on_success = bool(config.get("notify_success", True))
        self._notify_on_failure = bool(config.get("notify_failure", False))
        self._cache = {}
        self._cache_lock = threading.Lock()
        self._history_lock = threading.Lock()
        self._history = self._load_history()
        self._usage_lock = threading.Lock()
        self._usage_stats = self._load_usage_stats()
        self._failure_notify_lock = threading.Lock()
        self._failure_notify_times = {}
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
            if self._plugin_first_enabled():
                logger.warning(
                    f"[{self.plugin_name}] 检测到 MoviePilot 已开启“优先使用辅助识别”"
                    "（RECOGNIZE_PLUGIN_FIRST）。本插件只做原生识别失败后的兜底，"
                    "不会抢先调用 AI；请到系统设置关闭该选项并保存，"
                    "之后仅当原生识别失败时才会触发本插件"
                )
            elif model_label:
                notify_label = (
                    "成功+失败"
                    if self._notify and self._notify_on_success and self._notify_on_failure
                    else "仅成功"
                    if self._notify and self._notify_on_success
                    else "仅失败"
                    if self._notify and self._notify_on_failure
                    else "关闭"
                )
                logger.info(
                    f"[{self.plugin_name}] 已启用：使用 MoviePilot 内置智能助手模型 "
                    f"{model_label}，超时 {self._timeout:g} 秒，"
                    f"最低置信度 {self._confidence_threshold:.2f}，通知：{notify_label}，"
                    f"执行范围：{'仅整理/入库' if self._only_organize else '所有识别流程'}；"
                    "结果需通过内置 TMDB 校验"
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
        """注册详情页按钮用于清理识别历史的插件 API。"""
        return [
            {
                "path": "/clear_history",
                "endpoint": self.clear_history,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "清理 AI 识别记录",
            }
        ]

    def clear_history(self) -> Response[Dict[str, int]]:
        """清除最近识别记录和累计命中次数，保留 Token 统计与 AI/TMDB 缓存。"""
        lock = self._history_lock
        if lock is None:
            lock = threading.Lock()
            self._history_lock = lock
        cleared_count = 0
        with lock:
            history = self._history or {"total_hits": 0, "recent": []}
            recent = history.get("recent") or []
            cleared_count = max(int(history.get("total_hits") or 0), len(recent))
            cleared = {"total_hits": 0, "recent": []}
            try:
                self.save_data(HISTORY_DATA_KEY, cleared)
            except Exception as exc:
                logger.error(f"[{self.plugin_name}] 清理识别记录失败：{exc}")
                return Response(
                    success=False,
                    message="清理识别记录失败，请查看 MoviePilot 日志",
                    data={"cleared_count": 0},
                )
            self._history = cleared
        logger.info(f"[{self.plugin_name}] 已清理 {cleared_count} 条识别记录")
        return Response(
            success=True,
            message=f"已清理 {cleared_count} 条识别记录；Token 用量统计与识别缓存已保留",
            data={"cleared_count": cleared_count},
        )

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
                                                "请结合置信度和命中记录观察。每次真实模型调用"
                                                "都会尝试统计输入、输出与总 Token；开启通知后"
                                                "可通过 MoviePilot 已配置的通知渠道接收结果。"
                                                "本插件只做原生识别失败后的兜底；若检测到系统开启"
                                                "“优先使用辅助识别”（RECOGNIZE_PLUGIN_FIRST），"
                                                "插件会主动跳过 AI 调用，避免抢在原生识别之前。"
                                                "默认仅在 MoviePilot 整理/入库流程中执行，"
                                                "AI 候选还会通过 MoviePilot 内置 TMDB 校验："
                                                "优先使用官方中文名，没有中文名时才用英文，"
                                                "最终回填片名、年份、TMDB ID 与季集。"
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
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "only_organize",
                                            "label": "仅在整理/入库流程中执行",
                                            "hint": "默认开启：只响应整理链（app.chain.transfer.*）触发的识别失败；订阅、搜索、RSS、下载等后台识别不调用 AI。关闭后所有影视名称辅助识别都会执行。",
                                            "persistent-hint": True,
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
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "notify",
                                            "label": "启用识别通知",
                                            "hint": "通过 MoviePilot 已配置的通知渠道发送",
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
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "notify_success",
                                            "label": "识别成功时通知",
                                            "hint": "真实 AI 调用成功并回填时发送；缓存命中不重复通知",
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
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "notify_failure",
                                            "label": "失败或低置信度时通知",
                                            "hint": "包含超时、上游异常、格式错误和低置信度跳过；同类失败 5 分钟内最多通知一次",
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
                                                "它只解析模型返回的识别要素，再经 MoviePilot 内置"
                                                " TMDB 校验官方中文名、年份与 TMDB ID 后交给宿主重新匹配元数据。"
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
            "only_organize": True,
            "notify": False,
            "notify_success": True,
            "notify_failure": False,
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
        elif self._plugin_first_enabled():
            content.append(
                {
                    "component": "VAlert",
                    "props": {
                        "type": "warning",
                        "variant": "tonal",
                        "text": (
                            "检测到 MoviePilot 已开启“优先使用辅助识别”"
                            "（RECOGNIZE_PLUGIN_FIRST）。插件已暂停调用 AI，"
                            "避免抢在原生识别之前；请到系统设置关闭该选项并保存，"
                            "关闭后插件只会在原生识别失败时兜底。"
                        ),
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
                            f"{'仅在整理/入库流程执行' if self._only_organize else '所有识别流程可执行'}；"
                            "结果经内置 TMDB 校验（优先中文名）；"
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

        usage_stats = self._usage_snapshot()
        usage_input = self._format_number(usage_stats.get("input_tokens") or 0)
        usage_output = self._format_number(usage_stats.get("output_tokens") or 0)
        last_used_at = str(usage_stats.get("last_used_at") or "")
        content.append(
            {
                "component": "h3",
                "props": {"class": "text-h6 mt-4 mb-2"},
                "text": "Token 用量与调用统计",
            }
        )
        content.append(
            {
                "component": "VRow",
                "props": {"class": "mb-2"},
                "content": [
                    self._build_stat_card(
                        "总 Token",
                        self._format_number(usage_stats.get("total_tokens") or 0),
                        "mdi-counter",
                        "primary",
                        f"输入 {usage_input} · 输出 {usage_output}",
                    ),
                    self._build_stat_card(
                        "真实模型调用",
                        self._format_number(usage_stats.get("call_count") or 0),
                        "mdi-creation",
                        "info",
                        (
                            f"成功 {self._format_number(usage_stats.get('success_count') or 0)}"
                            f" · 跳过 {self._format_number(usage_stats.get('rejected_count') or 0)}"
                            f" · 失败 {self._format_number(usage_stats.get('failed_count') or 0)}"
                        ),
                    ),
                    self._build_stat_card(
                        "最近一次 Token",
                        (
                            self._format_number(usage_stats.get("last_total_tokens") or 0)
                            if last_used_at
                            else "—"
                        ),
                        "mdi-flash-outline",
                        "secondary",
                        (
                            f"输入 {self._format_number(usage_stats.get('last_input_tokens') or 0)}"
                            f" · 输出 {self._format_number(usage_stats.get('last_output_tokens') or 0)}"
                            if last_used_at
                            else "尚无模型调用"
                        ),
                    ),
                    self._build_stat_card(
                        "当前模型",
                        model_label or "未配置",
                        "mdi-robot-outline",
                        "success" if model_label else "warning",
                        f"最近调用：{last_used_at}" if last_used_at else "尚无调用记录",
                    ),
                ],
            }
        )

        recent = history.get("recent") or []
        content.append(
            {
                "component": "VRow",
                "props": {
                    "class": "mt-4 mb-1 align-center justify-space-between",
                },
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": "auto", "class": "py-1"},
                        "content": [
                            {
                                "component": "h3",
                                "props": {"class": "text-h6 mb-0"},
                                "text": "最近识别记录",
                            }
                        ],
                    },
                    {
                        "component": "VCol",
                        "props": {"cols": "auto", "class": "py-1"},
                        "content": [
                            {
                                "component": "VBtn",
                                "props": {
                                    "color": "error",
                                    "variant": "tonal",
                                    "size": "small",
                                    "prepend-icon": "mdi-delete-sweep-outline",
                                },
                                "text": "清理识别记录",
                                "events": {
                                    "click": {
                                        "api": (
                                            f"plugin/AgentRecognizeHelper/clear_history"
                                            f"?apikey={settings.API_TOKEN}"
                                        ),
                                        "method": "get",
                                    }
                                },
                            }
                        ],
                    },
                ],
            }
        )
        content.append(
            {
                "component": "div",
                "props": {"class": "text-caption text-medium-emphasis mb-2"},
                "text": (
                    "只清空最近识别记录和累计命中数；Token 用量统计、识别缓存、"
                    "插件配置与 MoviePilot 媒体库数据均会保留。"
                ),
            }
        )
        if recent:
            rows: List[Dict[str, Any]] = []
            for entry in recent:
                time_text = str(entry.get("time") or "")
                title_text = str(entry.get("title") or "")
                result_text = str(entry.get("result") or "")
                confidence_text = str(entry.get("confidence") or "")
                token_text = self._format_number(entry.get("total_tokens"))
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
                                "props": {
                                    "style": _TABLE_NOWRAP_CELL_STYLE
                                    + " text-align: right;"
                                },
                                "text": token_text,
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
                ("原始标题", "width: 30%;"),
                ("识别结果", "width: 30%;"),
                (
                    "置信度",
                    "width: 88px; white-space: nowrap; text-align: center;",
                ),
                (
                    "Token",
                    "width: 92px; white-space: nowrap; text-align: right;",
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
                    "component": "div",
                    "props": {
                        "class": "text-center text-body-2 text-medium-emphasis py-5",
                    },
                    "text": "暂无识别记录。成功回填后这里最多保留最近 30 条结果。",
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
        if self._only_organize and not self._is_organize_call():
            # NameRecognize 同时被订阅、搜索、RSS、下载等流程复用；默认只为整理链服务。
            logger.debug(
                f"[{self.plugin_name}] 非整理/入库流程触发，跳过 AI：{title}"
            )
            return
        if self._plugin_first_enabled():
            # 全局插件优先会让辅助识别先于原生执行；直接跳过可让宿主先走原生识别。
            logger.debug(
                f"[{self.plugin_name}] 当前为插件优先模式，跳过 AI 调用以等待原生识别：{title}"
            )
            return

        model_label = self._model_label() or "未配置"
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
                self._record_usage(exc.usage, model_label, "failed")
                self._set_error(title, str(exc))
                logger.warning(f"[{self.plugin_name}] AI 识别失败：{title} - {exc}")
                self._notify_failure(title, str(exc), exc.usage, model_label)
                return
            except Exception as exc:
                usage = TokenUsage()
                self._record_usage(usage, model_label, "failed")
                message = f"调用内置智能体时发生未预期异常：{exc}"
                self._set_error(title, message)
                logger.warning(f"[{self.plugin_name}] {title} - {message}")
                self._notify_failure(title, message, usage, model_label)
                return
            elapsed = max(0.0, time.monotonic() - started)
            if result.confidence + 1e-9 < self._confidence_threshold:
                self._record_usage(result.usage, model_label, "rejected")
                logger.info(
                    f"[{self.plugin_name}] 置信度 {result.confidence:.2f} 低于阈值 "
                    f"{self._confidence_threshold:.2f}，放弃回填："
                    f"{title} -> {result.summary()}（Token：{self._usage_text(result.usage)}）"
                )
                self._notify_failure(
                    title,
                    (
                        f"模型返回“{result.summary()}”的置信度 {result.confidence:.2f} "
                        f"低于阈值 {self._confidence_threshold:.2f}，未回填。"
                    ),
                    result.usage,
                    model_label,
                    low_confidence=True,
                )
                return
            try:
                result = resolve_with_tmdb(result)
            except TMDBMatchError as exc:
                elapsed = max(0.0, time.monotonic() - started)
                self._record_usage(result.usage, model_label, "failed")
                message = f"AI 识别候选“{result.summary()}”未通过 TMDB 校验：{exc}"
                self._set_error(title, message)
                logger.warning(
                    f"[{self.plugin_name}] TMDB 校验失败：{title} - "
                    f"{result.summary()} - {exc}（Token：{self._usage_text(result.usage)}）"
                )
                self._notify_failure(title, message, result.usage, model_label)
                return
            except Exception as exc:
                elapsed = max(0.0, time.monotonic() - started)
                self._record_usage(result.usage, model_label, "failed")
                message = f"TMDB 校验过程发生异常：{exc}"
                self._set_error(title, message)
                logger.warning(f"[{self.plugin_name}] {title} - {message}")
                self._notify_failure(title, message, result.usage, model_label)
                return
            elapsed = max(0.0, time.monotonic() - started)
            self._cache_put(cache_key, result)

        event_data["name"] = result.name
        event_data["year"] = result.year
        event_data["season"] = result.season
        event_data["episode"] = result.episode
        if result.tmdb_id is not None:
            event_data["tmdb_id"] = result.tmdb_id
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
            self._record_usage(result.usage, model_label, "success")
            logger.info(
                f"[{self.plugin_name}] AI 识别成功：{title} -> "
                f"{result.summary()}（置信度 {result.confidence:.2f}，"
                f"耗时 {elapsed:.1f} 秒，Token：{self._usage_text(result.usage)}）"
            )
        self._record_hit(title, result, source, from_cache=from_cache)
        if not from_cache:
            self._notify_success(title, result, elapsed, model_label)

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
    def _build_stat_card(
        label: str, value: str, icon: str, color: str, subtitle: str = ""
    ) -> Dict[str, Any]:
        """构建详情页单个 Token/调用统计卡片。"""
        return {
            "component": "VCol",
            "props": {"cols": 12, "sm": 6, "md": 3},
            "content": [
                {
                    "component": "VCard",
                    "props": {"variant": "tonal"},
                    "content": [
                        {
                            "component": "VCardText",
                            "props": {"class": "d-flex align-center ga-3"},
                            "content": [
                                {
                                    "component": "div",
                                    "props": {
                                        "class": "flex-grow-1",
                                        "style": "min-width: 0;",
                                    },
                                    "content": [
                                        {
                                            "component": "span",
                                            "props": {
                                                "class": "text-caption text-medium-emphasis text-truncate d-block"
                                            },
                                            "text": label,
                                        },
                                        {
                                            "component": "div",
                                            "props": {
                                                "class": "text-h6 text-truncate",
                                                "title": value,
                                            },
                                            "text": value,
                                        },
                                        {
                                            "component": "div",
                                            "props": {
                                                "class": "text-caption text-medium-emphasis text-truncate",
                                                "title": subtitle or "-",
                                            },
                                            "text": subtitle or "-",
                                        },
                                    ],
                                },
                                {
                                    "component": "VIcon",
                                    "props": {
                                        "color": color,
                                        "size": "28",
                                        "class": "flex-shrink-0",
                                    },
                                    "text": icon,
                                },
                            ],
                        }
                    ],
                }
            ],
        }

    @staticmethod
    def _format_number(value: Any) -> str:
        """把 Token 数或调用次数格式化为带千分位的非负整数，缺失值显示破折号。"""
        if value is None or isinstance(value, bool):
            return "—"
        try:
            number = max(0, int(value))
        except (TypeError, ValueError):
            return "—"
        return f"{number:,}"

    @staticmethod
    def _usage_values(usage: Optional[TokenUsage]) -> Tuple[int, int, int]:
        """归一化单次 Token 用量，保证总 Token 不小于输入与输出之和。"""
        if usage is None:
            return 0, 0, 0
        try:
            input_tokens = max(0, int(getattr(usage, "input_tokens", 0) or 0))
            output_tokens = max(0, int(getattr(usage, "output_tokens", 0) or 0))
            total_tokens = max(0, int(getattr(usage, "total_tokens", 0) or 0))
        except (TypeError, ValueError):
            return 0, 0, 0
        total_tokens = max(total_tokens, input_tokens + output_tokens)
        return input_tokens, output_tokens, total_tokens

    @classmethod
    def _usage_text(cls, usage: Optional[TokenUsage]) -> str:
        """生成用于日志和通知的 Token 用量文本。"""
        input_tokens, output_tokens, total_tokens = cls._usage_values(usage)
        if input_tokens or output_tokens or total_tokens:
            return (
                f"输入 {cls._format_number(input_tokens)} / "
                f"输出 {cls._format_number(output_tokens)} / "
                f"合计 {cls._format_number(total_tokens)}"
            )
        return "模型未返回 Token 用量"

    @staticmethod
    def _empty_usage_stats() -> Dict[str, Any]:
        """返回一份全新的零值 Token 与调用统计。"""
        return {
            "call_count": 0,
            "success_count": 0,
            "rejected_count": 0,
            "failed_count": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "last_used_at": "",
            "last_input_tokens": 0,
            "last_output_tokens": 0,
            "last_total_tokens": 0,
            "last_model": "",
        }

    def _load_usage_stats(self) -> Dict[str, Any]:
        """从插件数据存储加载累计 Token 与调用统计，损坏或缺失时回退为零值。"""
        stats = self._empty_usage_stats()
        try:
            stored = self.get_data(USAGE_DATA_KEY)
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] 读取 Token 用量统计失败：{exc}")
            return stats
        if not isinstance(stored, dict):
            return stats
        int_fields = (
            "call_count",
            "success_count",
            "rejected_count",
            "failed_count",
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "last_input_tokens",
            "last_output_tokens",
            "last_total_tokens",
        )
        for key in int_fields:
            try:
                stats[key] = max(0, int(stored.get(key) or 0))
            except (TypeError, ValueError):
                stats[key] = 0
        stats["last_used_at"] = str(stored.get("last_used_at") or "")
        stats["last_model"] = str(stored.get("last_model") or "")
        stats["total_tokens"] = max(
            stats["total_tokens"], stats["input_tokens"] + stats["output_tokens"]
        )
        stats["last_total_tokens"] = max(
            stats["last_total_tokens"],
            stats["last_input_tokens"] + stats["last_output_tokens"],
        )
        return stats

    def _usage_snapshot(self) -> Dict[str, Any]:
        """在锁保护下返回 Token 与调用统计副本，供详情页安全读取。"""
        lock = self._usage_lock
        if lock is None:
            return dict(self._usage_stats or self._empty_usage_stats())
        with lock:
            return dict(self._usage_stats or self._empty_usage_stats())

    def _record_usage(
        self, usage: Optional[TokenUsage], model_label: str, outcome: str
    ) -> None:
        """累计一次真实模型调用的 Token 与结果统计，并持久化到插件数据表。"""
        input_tokens, output_tokens, total_tokens = self._usage_values(usage)
        lock = self._usage_lock
        if lock is None:
            return
        with lock:
            stats = dict(self._usage_stats or self._empty_usage_stats())
            stats["call_count"] = int(stats.get("call_count") or 0) + 1
            if outcome == "success":
                stats["success_count"] = int(stats.get("success_count") or 0) + 1
            elif outcome == "rejected":
                stats["rejected_count"] = int(stats.get("rejected_count") or 0) + 1
            else:
                stats["failed_count"] = int(stats.get("failed_count") or 0) + 1
            stats["input_tokens"] = int(stats.get("input_tokens") or 0) + input_tokens
            stats["output_tokens"] = int(stats.get("output_tokens") or 0) + output_tokens
            stats["total_tokens"] = int(stats.get("total_tokens") or 0) + total_tokens
            stats["last_used_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            stats["last_input_tokens"] = input_tokens
            stats["last_output_tokens"] = output_tokens
            stats["last_total_tokens"] = total_tokens
            stats["last_model"] = model_label
            self._usage_stats = stats
            try:
                self.save_data(USAGE_DATA_KEY, stats)
            except Exception as exc:
                logger.warning(f"[{self.plugin_name}] 保存 Token 用量统计失败：{exc}")

    def _send_notification(self, title: str, text: str) -> None:
        """通过 MoviePilot 通知渠道发送文本通知，通知失败不影响识别流程。"""
        try:
            self.post_message(mtype=MessageType.Plugin, title=title, text=text)
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] 发送通知失败：{exc}")

    def _notify_success(
        self,
        raw_title: str,
        result: AIRecognitionResult,
        elapsed: float,
        model_label: str,
    ) -> None:
        """在真实 AI 调用成功回填后发送包含识别结果与 Token 用量的通知。"""
        if not self._notify or not self._notify_on_success:
            return
        text = "\n".join(
            [
                "AI 识别成功并经 TMDB 校验，结果已回填给 MoviePilot。",
                f"原始标题：{raw_title}",
                f"识别结果：{result.summary()}",
                *(
                    [f"TMDB ID：{result.tmdb_id}"]
                    if result.tmdb_id is not None
                    else []
                ),
                f"置信度：{result.confidence:.2f}",
                f"模型：{model_label or '未配置'}",
                f"耗时：{elapsed:.1f} 秒",
                f"Token：{self._usage_text(result.usage)}",
            ]
        )
        self._send_notification(f"{self.plugin_name} · 识别成功", text)

    def _notify_failure(
        self,
        raw_title: str,
        message: str,
        usage: Optional[TokenUsage],
        model_label: str,
        low_confidence: bool = False,
    ) -> None:
        """发送失败或低置信度跳过通知；同一标题同一原因五分钟内最多发送一次。"""
        if not self._notify or not self._notify_on_failure:
            return
        now = time.monotonic()
        throttle_key = f"{raw_title}\n{message}"
        lock = self._failure_notify_lock
        if lock is not None:
            with lock:
                times = self._failure_notify_times
                if times is None:
                    times = {}
                    self._failure_notify_times = times
                last = times.get(throttle_key)
                if last is not None and now - last < FAILURE_NOTIFY_INTERVAL_SECONDS:
                    return
                if throttle_key not in times and len(times) >= 256:
                    oldest = min(times, key=lambda key: times[key])
                    times.pop(oldest, None)
                times[throttle_key] = now
        text = "\n".join(
            [
                (
                    "AI 返回了结果，但置信度低于阈值，未回填给 MoviePilot。"
                    if low_confidence
                    else "AI 识别失败，未回填给 MoviePilot。"
                ),
                f"原始标题：{raw_title}",
                f"原因：{self._truncate(message, 500)}",
                f"模型：{model_label or '未配置'}",
                f"Token：{self._usage_text(usage)}",
            ]
        )
        title = (
            f"{self.plugin_name} · 低置信度跳过"
            if low_confidence
            else f"{self.plugin_name} · 识别失败"
        )
        self._send_notification(title, text)

    @staticmethod
    def _model_label() -> str:
        """读取当前内置智能助手模型标识，仅用于展示和缓存隔离，不读取密钥。"""
        provider = str(getattr(settings, "LLM_PROVIDER", "") or "").strip()
        model = str(getattr(settings, "LLM_MODEL", "") or "").strip()
        if provider and model:
            return f"{provider} / {model}"
        return model or provider

    @staticmethod
    def _plugin_first_enabled() -> bool:
        """读取 MoviePilot 的插件优先开关；开启时本插件必须跳过以避免抢先识别。"""
        value = getattr(settings, "RECOGNIZE_PLUGIN_FIRST", False)
        if isinstance(value, str):
            return value.strip().casefold() in {"1", "true", "yes", "on"}
        return bool(value)

    @staticmethod
    def _is_organize_call() -> bool:
        """判断当前 NameRecognize 是否由整理/入库链触发。

        MoviePilot v3 的 NameRecognize 载荷只有 title，没有触发来源字段。
        同步派发不会切线程，因此检查调用栈中的整理链模块即可把订阅、RSS、
        搜索、下载等流程与真正的整理/入库识别区分开。
        """
        try:
            frame = sys._getframe(1)
        except (AttributeError, ValueError):
            return False
        try:
            while frame is not None:
                module = str(frame.f_globals.get("__name__", "") or "")
                for prefix in _ORGANIZE_CALLER_PREFIXES:
                    if module == prefix or module.startswith(prefix + "."):
                        return True
                frame = frame.f_back
            return False
        finally:
            del frame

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
        recent: List[Dict[str, Any]] = []
        if isinstance(recent_raw, list):
            for item in recent_raw[:MAX_RECENT_HITS]:
                if not isinstance(item, dict):
                    continue
                raw_tokens = item.get("total_tokens")
                token_count: Optional[int] = None
                if raw_tokens is not None and raw_tokens != "" and not isinstance(raw_tokens, bool):
                    try:
                        token_count = max(0, int(raw_tokens))
                    except (TypeError, ValueError):
                        token_count = None
                recent.append(
                    {
                        "time": str(item.get("time") or ""),
                        "title": str(item.get("title") or ""),
                        "result": str(item.get("result") or ""),
                        "confidence": str(item.get("confidence") or ""),
                        "total_tokens": token_count,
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
        self,
        raw_title: str,
        result: AIRecognitionResult,
        source: str,
        from_cache: bool = False,
    ) -> None:
        """把一次成功回填追加到内存和持久化历史，保存失败不影响识别结果。"""
        token_count: Optional[int]
        if from_cache:
            token_count = 0
        else:
            _input_tokens, _output_tokens, total_tokens = self._usage_values(result.usage)
            token_count = total_tokens if total_tokens > 0 else None
        entry = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "title": self._truncate(raw_title, 160),
            "result": result.summary(),
            "confidence": f"{result.confidence:.2f}",
            "total_tokens": token_count,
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
