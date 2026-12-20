from strmlinkguard.notifications import format_notification


def test_manual_notification_has_clear_sections_and_formatted_counts():
    text = format_notification(
        "manual",
        {"scanned": 10045, "valid": 10032, "missing": 8, "skipped": 5},
        {"dry_run": False, "deleted_strm": 8, "deleted_files": 16, "deleted_dirs": 0},
    )

    assert text.splitlines() == [
        "任务来源：手动触发",
        "执行模式：真实清理",
        "",
        "【扫描统计】",
        "• 扫描 STRM：10,045",
        "• 远端有效：10,032",
        "• 确认缺失：8",
        "• 跳过 / 状态未知：5",
        "",
        "【处理结果】",
        "• 已删除 STRM：8",
        "• 已删除文件总数：16（含 STRM 和配套文件）",
        "• 已清理空文件夹：0",
    ]


def test_dry_run_notification_reports_candidates_without_claiming_deletion():
    text = format_notification(
        "scheduled",
        {"scanned": 2, "valid": 1, "missing": 1, "candidate_files": 2},
        {"dry_run": True},
    )

    assert "任务来源：定时任务" in text
    assert "执行模式：演练（未执行删除）" in text
    assert "• 拟处理 STRM：1" in text
    assert "• 拟处理文件总数：2（含 STRM 和配套文件）" in text
    assert "• 空文件夹：演练模式下不会清理" in text
    assert "已删除 STRM" not in text


def test_quarantine_notification_separates_deleted_and_quarantined_totals():
    text = format_notification(
        "scheduled",
        {"scanned": 3, "valid": 1, "missing": 2},
        {"dry_run": False, "deleted_files": 1, "quarantined_files": 3, "deleted_dirs": 2},
    )

    assert "• 物理删除文件：1（含 STRM 和配套文件）" in text
    assert "• 移入隔离区文件：3（含 STRM 和配套文件）" in text
    assert "• 已清理空文件夹：2" in text
