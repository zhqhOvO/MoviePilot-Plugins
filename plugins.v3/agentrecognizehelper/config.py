"""AgentRecognizeHelper 的配置模型与 Vuetify 表单。

MoviePilot 会把插件表单提交的值直接作为 JSON 传入插件。不同版本的前端、
环境变量迁移或手工编辑配置时，布尔值可能是 ``bool``、数字或字符串；
因此配置解析必须集中处理，不能在业务代码中大量使用 ``bool(value)``。

本模块只包含无副作用的配置逻辑，方便插件入口和单元测试复用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

from .recognizer import DEFAULT_PROMPT

MAX_TIMEOUT_SECONDS = 300.0
MIN_TIMEOUT_SECONDS = 10.0
DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_CONFIDENCE_THRESHOLD = 0.6

_TRUE_VALUES = frozenset({"1", "true", "yes", "y", "on", "enable", "enabled", "是", "开启"})
_FALSE_VALUES = frozenset({"0", "false", "no", "n", "off", "disable", "disabled", "否", "关闭"})


def to_bool(value: Any, default: bool = False) -> bool:
    """把表单/环境变量中的值安全转换为布尔值。

    特别注意：``bool("false")`` 的结果是 ``True``，这是插件配置中很容易
    造成误启用的隐患。无法识别的字符串回退到调用方提供的默认值。
    """

    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized in _TRUE_VALUES:
            return True
        if normalized in _FALSE_VALUES:
            return False
    return default


def to_float(value: Any, default: float) -> float:
    """把配置值转换为有限浮点数；空值、非法值和 NaN 使用默认值。"""

    if value is None or value == "":
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _clamp_timeout(value: Any) -> float:
    return min(
        MAX_TIMEOUT_SECONDS,
        max(MIN_TIMEOUT_SECONDS, to_float(value, DEFAULT_TIMEOUT_SECONDS)),
    )


def _clamp_confidence(value: Any) -> float:
    return min(1.0, max(0.0, to_float(value, DEFAULT_CONFIDENCE_THRESHOLD)))


@dataclass(frozen=True)
class PluginConfig:
    """插件运行配置的规范化快照。"""

    enabled: bool = False
    only_organize: bool = True
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD
    prompt: str = DEFAULT_PROMPT
    notify: bool = False
    notify_success: bool = True
    notify_failure: bool = False

    @classmethod
    def from_mapping(cls, config: Optional[Mapping[str, Any]]) -> "PluginConfig":
        """从宿主传入的配置字典生成规范化对象。"""

        source = config if isinstance(config, Mapping) else {}
        prompt = str(source.get("prompt") or "").strip() or DEFAULT_PROMPT
        return cls(
            enabled=to_bool(source.get("enabled"), False),
            only_organize=to_bool(source.get("only_organize"), True),
            timeout=_clamp_timeout(source.get("timeout")),
            confidence_threshold=_clamp_confidence(source.get("confidence_threshold")),
            prompt=prompt,
            notify=to_bool(source.get("notify"), False),
            notify_success=to_bool(source.get("notify_success"), True),
            notify_failure=to_bool(source.get("notify_failure"), False),
        )

    def as_dict(self) -> Dict[str, Any]:
        """返回可直接作为 MoviePilot 表单默认值的普通字典。"""

        return {
            "enabled": self.enabled,
            "only_organize": self.only_organize,
            "timeout": self.timeout,
            "confidence_threshold": self.confidence_threshold,
            "prompt": self.prompt,
            "notify": self.notify,
            "notify_success": self.notify_success,
            "notify_failure": self.notify_failure,
        }


def _switch(model: str, label: str, hint: str) -> Dict[str, Any]:
    """构造统一样式的开关控件。"""

    return {
        "component": "VSwitch",
        "props": {
            "model": model,
            "label": label,
            "hint": hint,
            "persistent-hint": True,
            "density": "comfortable",
        },
    }


def _text_field(
    model: str,
    label: str,
    hint: str,
    *,
    minimum: Optional[float] = None,
    maximum: Optional[float] = None,
    step: Optional[float] = None,
) -> Dict[str, Any]:
    """构造数值输入控件，避免页面中重复堆叠 props。"""

    props: Dict[str, Any] = {
        "model": model,
        "label": label,
        "type": "number",
        "hint": hint,
        "persistent-hint": True,
        "density": "comfortable",
    }
    if minimum is not None:
        props["min"] = minimum
    if maximum is not None:
        props["max"] = maximum
    if step is not None:
        props["step"] = step
    return {"component": "VTextField", "props": props}


def _col(content: Dict[str, Any], *, md: Optional[int] = None) -> Dict[str, Any]:
    """构造响应式列；窄屏占满宽度，桌面端按 md 分栏。"""

    props: Dict[str, Any] = {"cols": 12, "class": "py-1"}
    if md is not None:
        props["md"] = md
    return {"component": "VCol", "props": props, "content": [content]}


def _section(title: str, description: str, content: list[Dict[str, Any]]) -> Dict[str, Any]:
    """构造配置页分组卡片，改善长表单的层级和间距。"""

    return {
        "component": "VCard",
        "props": {"variant": "outlined", "class": "mb-4"},
        "content": [
            {
                "component": "div",
                "props": {"class": "px-4 pt-4 text-subtitle-1 font-weight-medium"},
                "text": title,
            },
            {
                "component": "div",
                "props": {"class": "px-4 pt-1 text-caption text-medium-emphasis"},
                "text": description,
            },
            {
                "component": "VCardText",
                "props": {"class": "pt-2"},
                "content": [
                    {
                        "component": "VRow",
                        "props": {"class": "ma-n1"},
                        "content": content,
                    }
                ],
            },
        ],
    }


def build_form() -> Tuple[list[dict], Dict[str, Any]]:
    """返回分组后的 MoviePilot Vuetify JSON 配置表单和默认值。"""

    intro = {
        "component": "VAlert",
        "props": {
            "type": "info",
            "variant": "tonal",
            "class": "mb-4",
            "text": (
                "本插件复用 MoviePilot 系统智能助手的 Provider、模型、密钥、Base URL 与代理，"
                "不会在插件中保存 API Key。默认只在整理/入库流程中作为原生识别失败后的兜底；"
                "AI 候选还会通过内置 TMDB 校验，调用结果和 Token 用量会记录在详情页。"
                "若系统开启“优先使用辅助识别”（RECOGNIZE_PLUGIN_FIRST），插件会主动等待原生识别，不会抢先调用 AI。"
            ),
        },
    }

    basic = _section(
        "运行范围",
        "先配置开关，再决定是否限制在整理/入库链路中执行。",
        [
            _col(
                _switch(
                    "enabled",
                    "启用智能体辅助识别",
                    "开启后监听 NameRecognize 链式事件。",
                ),
                md=6,
            ),
            _col(
                _switch(
                    "only_organize",
                    "仅在整理/入库流程中执行",
                    "默认开启：订阅、搜索、RSS、下载等后台识别不会调用 AI。关闭后所有识别流程都可执行。",
                ),
                md=6,
            ),
        ],
    )

    strategy = _section(
        "识别策略",
        "数值会在插件启动时自动限制到安全范围；低置信度结果不会写回 MoviePilot。",
        [
            _col(
                _text_field(
                    "timeout",
                    "单次调用超时（秒）",
                    "默认 120 秒，允许 10–300 秒。",
                    minimum=MIN_TIMEOUT_SECONDS,
                    maximum=MAX_TIMEOUT_SECONDS,
                    step=1,
                ),
                md=6,
            ),
            _col(
                _text_field(
                    "confidence_threshold",
                    "最低置信度（0–1）",
                    "默认 0.6；低于阈值不回填，填 0 表示不过滤。",
                    minimum=0,
                    maximum=1,
                    step=0.05,
                ),
                md=6,
            ),
        ],
    )

    notification = _section(
        "通知设置",
        "通知通过 MoviePilot 已配置的通知渠道发送；缓存命中不会重复发送成功通知。",
        [
            _col(
                _switch(
                    "notify",
                    "启用识别通知",
                    "关闭后不发送成功、失败或低置信度通知。",
                ),
                md=4,
            ),
            _col(
                _switch(
                    "notify_success",
                    "识别成功时通知",
                    "真实 AI 调用成功并经 TMDB 校验后发送。",
                ),
                md=4,
            ),
            _col(
                _switch(
                    "notify_failure",
                    "失败或低置信度时通知",
                    "同一标题同一原因 5 分钟内最多发送一次。",
                ),
                md=4,
            ),
        ],
    )

    prompt = {
        "component": "VCard",
        "props": {"variant": "outlined", "class": "mb-4"},
        "content": [
            {
                "component": "div",
                "props": {"class": "px-4 pt-4 text-subtitle-1 font-weight-medium"},
                "text": "智能体提示词",
            },
            {
                "component": "VCardText",
                "props": {"class": "pt-2"},
                "content": [
                    {
                        "component": "VTextarea",
                        "props": {
                            "model": "prompt",
                            "label": "智能体识别提示词",
                            "rows": 12,
                            "auto-grow": True,
                            "clearable": True,
                            "persistent-hint": True,
                            "density": "comfortable",
                            "hint": (
                                "默认提示词要求模型只返回包含 name、english_name、year、"
                                "media_type、season、episode、confidence 的 JSON；清空保存会恢复默认提示词。"
                            ),
                        },
                    }
                ],
            },
        ],
    }

    safety = {
        "component": "VAlert",
        "props": {
            "type": "warning",
            "variant": "tonal",
            "text": (
                "使用前请先在 MoviePilot 系统设置中确认内置智能助手可以正常对话。"
                "插件不会执行模型返回的指令，也不会改名、移动、删除或改写媒体文件；"
                "只解析结构化结果，经 TMDB 校验后交给宿主继续识别。"
            ),
        },
    }

    return [
        {
            "component": "VForm",
            "props": {"class": "pa-1"},
            "content": [intro, basic, strategy, notification, prompt, safety],
        }
    ], PluginConfig().as_dict()


__all__ = [
    "DEFAULT_CONFIDENCE_THRESHOLD",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_TIMEOUT_SECONDS",
    "MIN_TIMEOUT_SECONDS",
    "PluginConfig",
    "build_form",
    "to_bool",
    "to_float",
]
