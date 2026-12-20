from __future__ import annotations

from typing import Any

try:
    from jinja2 import Undefined
    from jinja2.sandbox import SandboxedEnvironment
except ImportError:  # 单测或非 MP 环境可不安装宿主依赖
    Undefined = None
    SandboxedEnvironment = None


_SOURCE_LABELS = {
    "manual": "手动触发",
    "scheduled": "定时任务",
}

# 可在配置页直接修改的 Jinja2 模板默认值。
DEFAULT_NOTIFICATION_TEMPLATE = """任务来源：{{ source_label }}
执行模式：{{ mode_label }}

【扫描统计】
• 扫描 STRM：{{ scanned|count }}
• 远端有效：{{ valid|count }}
• 确认缺失：{{ missing|count }}
• 跳过 / 状态未知：{{ skipped_total|count }}
{% if remote_duplicate_candidates or remote_duplicate_groups %}
• 远端重复候选：{{ remote_duplicate_groups|count }} 组 / {{ remote_duplicate_candidates|count }} 个
{% endif %}
【处理结果】{% if dry_run %}
• 拟处理 STRM：{{ missing|count }}
• 拟处理文件总数：{{ candidate_files|count }}（含 STRM 和配套文件）
• 空文件夹：扫描预览不会清理
{% elif quarantined_files > 0 %}
• 物理删除文件：{{ deleted_files|count }}（含 STRM 和配套文件）
• 移入隔离区文件：{{ quarantined_files|count }}（含 STRM 和配套文件）
• 已清理空文件夹：{{ deleted_dirs|count }}
{% else %}
• 已删除 STRM：{{ deleted_strm|count }}
• 已删除文件总数：{{ deleted_files|count }}（含 STRM 和配套文件）
• 已清理空文件夹：{{ deleted_dirs|count }}
{% endif %}
{% if remote_candidate_files or remote_deleted_files or remote_already_missing or remote_skipped %}
{% if remote_dry_run %}
• 拟删除远端旧重复文件：{{ remote_candidate_files|count }}
{% else %}
• 已删除远端旧重复文件：{{ remote_deleted_files|count }}
• 远端已不存在：{{ remote_already_missing|count }}
• 远端跳过：{{ remote_skipped|count }}
{% endif %}
{% endif %}"""


def _count(value: Any) -> str:
    try:
        return f"{int(value or 0):,}"
    except (TypeError, ValueError):
        return "0"


def _number(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _context(source: str, scan: dict[str, Any], apply: dict[str, Any]) -> dict[str, Any]:
    source_label = _SOURCE_LABELS.get(str(source).strip().casefold(), str(source or "未知"))
    dry_run = bool(apply.get("dry_run", True))
    skipped_total = _number(scan.get("skipped")) + _number(scan.get("unknown_mappings"))
    values: dict[str, Any] = {
        "source": source,
        "source_label": source_label,
        "dry_run": dry_run,
        "mode_label": "扫描预览（未执行删除）" if dry_run else "真实清理",
        "skipped_total": skipped_total,
        "remote_candidate_files": _number(apply.get("remote_candidate_files", scan.get("remote_candidate_files", 0))),
        "remote_dry_run": bool(apply.get("remote_dry_run", True)),
        "scan": scan,
        "apply": apply,
    }
    # 两个原始字典和常用扁平统计同时可用；适合自定义通知模板。
    values.update(scan)
    values.update(apply)
    values["source"] = source
    values["source_label"] = source_label
    values["mode_label"] = "扫描预览（未执行删除）" if dry_run else "真实清理"
    values["skipped_total"] = skipped_total
    values["remote_candidate_files"] = _number(apply.get("remote_candidate_files", scan.get("remote_candidate_files", 0)))
    values["remote_dry_run"] = bool(apply.get("remote_dry_run", True))
    values.setdefault("remote_duplicate_groups", _number(scan.get("remote_duplicate_groups")))
    values.setdefault("remote_duplicate_candidates", _number(scan.get("remote_duplicate_candidates")))
    for name in (
        "scanned", "valid", "missing", "candidate_files", "deleted_files", "deleted_strm",
        "deleted_dirs", "quarantined_files", "remote_deleted_files", "remote_already_missing",
        "remote_skipped",
    ):
        values[name] = _number(values.get(name))
    return values


def render_notification(template: str, source: str, scan: dict[str, Any], apply: dict[str, Any]) -> str:
    if SandboxedEnvironment is None or Undefined is None:
        raise RuntimeError("MoviePilot 通知模板渲染需要宿主提供 Jinja2")
    environment = SandboxedEnvironment(
        autoescape=False,
        undefined=Undefined,
        trim_blocks=False,
        lstrip_blocks=True,
    )
    environment.filters["count"] = _count
    rendered = environment.from_string(template).render(**_context(source, scan, apply))
    # Jinja 控制标签单独占行时会留下空白；压缩连续空行，保留模板显式的分段留白。
    lines: list[str] = []
    for line in rendered.splitlines():
        cleaned = line.rstrip()
        if not cleaned and (not lines or not lines[-1]):
            continue
        lines.append(cleaned)
    return "\n".join(lines).strip()


def format_notification(
    source: str,
    scan: dict[str, Any],
    apply: dict[str, Any],
    template: str | None = None,
) -> str:
    """使用可配置的 Jinja2 模板生成 MoviePilot 通知；模板错误时回退默认模板。"""
    selected = str(template or "").strip() or DEFAULT_NOTIFICATION_TEMPLATE
    try:
        rendered = render_notification(selected, source, scan, apply)
        # 站点/种子通知字段不属于本插件的清理任务上下文；若模板最终为空，
        # 使用内置统计报告，避免任务完成时发送空通知。
        if rendered:
            return rendered
    except Exception:
        # 配置错误不应阻断任务完成通知；回退也不执行任何文件操作。
        pass
    return render_notification(DEFAULT_NOTIFICATION_TEMPLATE, source, scan, apply)
