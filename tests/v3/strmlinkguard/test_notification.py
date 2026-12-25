from strmlinkguard.notifications import DEFAULT_NOTIFICATION_TEMPLATE, format_notification, render_notification


def test_manual_notification_shows_only_completed_processing_results():
    text = format_notification(
        "manual",
        {"scanned": 10045, "valid": 10032, "missing": 8, "skipped": 5},
        {"dry_run": False, "deleted_strm": 8, "deleted_files": 16, "deleted_dirs": 0},
    )

    assert text.splitlines() == [
        "【处理结果】",
        "• 已删除 STRM：8",
        "• 已删除文件总数：16（含 STRM 和配套文件）",
        "• 已清理空文件夹：0",
    ]


def test_dry_run_notification_does_not_report_proposed_processing():
    text = format_notification(
        "scheduled",
        {"scanned": 2, "valid": 1, "missing": 1, "candidate_files": 2},
        {"dry_run": True},
    )

    assert text == ""
    assert "拟处理" not in text
    assert "扫描统计" not in text
    assert "已删除 STRM" not in text


def test_custom_jinja2_template_supports_conditionals_and_host_variables():
    template = """{% if source_label %}来源：{{ source_label }}{% endif %}
{% if missing %}缺失：{{ missing|count }}{% endif %}
{% if remote_deleted_files %}远端删除：{{ remote_deleted_files|count }}{% endif %}"""
    text = render_notification(
        template,
        "manual",
        {"scanned": 10, "missing": 2},
        {"dry_run": False, "remote_deleted_files": 3},
    )

    assert text.splitlines() == ["来源：手动触发", "缺失：2", "远端删除：3"]


def test_invalid_custom_template_falls_back_to_default_notification():
    text = format_notification("manual", {"scanned": 1}, {"dry_run": True}, "{% if broken %}")
    assert text == ""


def test_template_with_only_unavailable_torrent_variables_falls_back_to_default_template():
    template = "{% if site_name %}站点：{{ site_name }}{% endif %}{% if torrent_title %}种子：{{ torrent_title }}{% endif %}"
    text = format_notification("manual", {"scanned": 3, "valid": 2}, {"dry_run": True}, template)

    assert text == ""


def test_default_notification_template_omits_remote_proposals():
    text = format_notification(
        "scheduled",
        {"scanned": 1, "remote_duplicate_groups": 1, "remote_duplicate_candidates": 2},
        {"dry_run": True, "remote_candidate_files": 2, "remote_dry_run": True},
        DEFAULT_NOTIFICATION_TEMPLATE,
    )
    assert "远端重复候选" not in text
    assert "拟删除远端旧重复文件" not in text
