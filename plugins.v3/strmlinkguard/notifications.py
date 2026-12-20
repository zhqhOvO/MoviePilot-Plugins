from __future__ import annotations

from typing import Any


_SOURCE_LABELS = {
    "manual": "手动触发",
    "scheduled": "定时任务",
}


def _count(value: Any) -> str:
    try:
        return f"{int(value or 0):,}"
    except (TypeError, ValueError):
        return "0"


def format_notification(source: str, scan: dict[str, Any], apply: dict[str, Any]) -> str:
    """Format a compact, plain-text MoviePilot notification with stable line breaks."""
    source_label = _SOURCE_LABELS.get(str(source).strip().casefold(), str(source or "未知"))
    dry_run = bool(apply.get("dry_run", True))
    skipped = int(scan.get("skipped", 0) or 0) + int(scan.get("unknown_mappings", 0) or 0)

    lines = [
        f"任务来源：{source_label}",
        f"执行模式：{'演练（未执行删除）' if dry_run else '真实清理'}",
        "",
        "【扫描统计】",
        f"• 扫描 STRM：{_count(scan.get('scanned'))}",
        f"• 远端有效：{_count(scan.get('valid'))}",
        f"• 确认缺失：{_count(scan.get('missing'))}",
        f"• 跳过 / 状态未知：{_count(skipped)}",
        "",
        "【处理结果】",
    ]

    if dry_run:
        lines.extend([
            f"• 拟处理 STRM：{_count(scan.get('missing'))}",
            f"• 拟处理文件总数：{_count(scan.get('candidate_files'))}（含 STRM 和配套文件）",
            "• 空文件夹：演练模式下不会清理",
        ])
    elif int(apply.get("quarantined_files", 0) or 0) > 0:
        lines.extend([
            f"• 物理删除文件：{_count(apply.get('deleted_files'))}（含 STRM 和配套文件）",
            f"• 移入隔离区文件：{_count(apply.get('quarantined_files'))}（含 STRM 和配套文件）",
            f"• 已清理空文件夹：{_count(apply.get('deleted_dirs'))}",
        ])
    else:
        lines.extend([
            f"• 已删除 STRM：{_count(apply.get('deleted_strm'))}",
            f"• 已删除文件总数：{_count(apply.get('deleted_files'))}（含 STRM 和配套文件）",
            f"• 已清理空文件夹：{_count(apply.get('deleted_dirs'))}",
        ])

    return "\n".join(lines)
