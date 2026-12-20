from __future__ import annotations

from pathlib import Path

from strmlinkguard.core import (
    GuardError,
    GuardScanner,
    RemoteItem,
    RemoteUnknown,
    apply_groups,
    apply_manual_remote_delete,
    apply_remote_duplicates,
)


class MockRemote:
    def __init__(self, items: dict[str, list[RemoteItem]], roots: dict[str, RemoteItem] | None = None, fail: Exception | None = None):
        self.items = items
        self.roots = roots or {}
        self.fail = fail
        self.deleted: list[str] = []
        self.deleted_ids: list[str] = []

    def get_item_strict(self, storage: str, path: str):
        if self.fail:
            raise self.fail
        return self.roots.get(path, RemoteItem(storage, path, "dir", Path(path).name))

    def list_dir(self, item: RemoteItem):
        if self.fail:
            raise self.fail
        return self.items.get(item.path, [])

    def delete_file(self, item: RemoteItem):
        self.deleted.append(item.path)
        self.deleted_ids.append(str(item.fileid or ""))
        for parent, children in list(self.items.items()):
            self.items[parent] = [child for child in children if str(child.fileid or "") != str(item.fileid or "")]
        return True


def remote_file(
    storage: str,
    path: str,
    *,
    fileid: str | None = None,
    modify_time: float | None = None,
    size: int | None = 100,
) -> RemoteItem:
    return RemoteItem(storage, path, "file", Path(path).name, fileid=fileid, modify_time=modify_time, size=size)


def remote_dir(storage: str, path: str) -> RemoteItem:
    return RemoteItem(storage, path, "dir", Path(path).name)


def scanner(remote: MockRemote, *, remote_dedupe_enabled: bool = False) -> GuardScanner:
    return GuardScanner(remote, media_extensions=[".mkv", ".mp4"], remote_dedupe_enabled=remote_dedupe_enabled)


def test_existing_remote_file_is_not_deleted(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("/媒体库/Movie.mkv", encoding="utf-8")
    remote = MockRemote({"/媒体库": [remote_file("115", "/媒体库/Movie.mkv")]})
    report = scanner(remote).scan([{"name": "x", "local": str(root), "remote": "/媒体库"}], "115")
    assert report.valid == 1
    assert report.groups == []
    result = apply_groups(report.groups, dry_run=False, allow_delete=True)
    assert result.deleted_files == 0
    assert (root / "Movie.strm").exists()


def test_missing_remote_deletes_strm_and_exact_mediainfo(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    strm = root / "Movie.strm"
    info = root / "Movie-mediainfo.json"
    other = root / "Movie.nfo"
    strm.write_text("missing", encoding="utf-8")
    info.write_text("{}", encoding="utf-8")
    other.write_text("keep", encoding="utf-8")
    remote = MockRemote({"/媒体库": []})
    report = scanner(remote).scan([{"name": "x", "local": str(root), "remote": "/媒体库"}], "115")
    assert report.missing == 1
    result = apply_groups(report.groups, dry_run=False, allow_delete=True)
    assert result.deleted_strm == 1
    assert result.deleted_files == 2
    assert not strm.exists()
    assert not info.exists()
    assert other.exists()


def test_remote_exception_is_fail_closed(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    strm = root / "Movie.strm"
    strm.write_text("x", encoding="utf-8")
    report = scanner(MockRemote({}, fail=TimeoutError("timeout"))).scan([{"name": "x", "local": str(root), "remote": "/媒体库"}], "115")
    assert report.unknown_mappings == 1
    assert report.groups == []
    assert strm.exists()


def test_path_escape_is_rejected(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    outside = tmp_path / "outside.strm"
    outside.write_text("x", encoding="utf-8")
    from strmlinkguard.core import ensure_under_root
    try:
        ensure_under_root(outside, root)
    except GuardError:
        pass
    else:
        raise AssertionError("expected path escape rejection")


def test_cross_platform_case_and_unicode_normalization(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Café.STRM").write_text("x", encoding="utf-8")
    remote = MockRemote({"/媒体库": [remote_file("115", "/媒体库/CAFE\u0301.mkv")]})
    report = scanner(remote).scan([{"name": "x", "local": str(root), "remote": "\\媒体库\\"}], "115")
    assert report.valid == 1


def test_multiple_mappings(tmp_path: Path):
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    (root_a / "A.strm").write_text("x", encoding="utf-8")
    (root_b / "B.strm").write_text("x", encoding="utf-8")
    remote = MockRemote({"/媒体库": [remote_file("115", "/媒体库/A.mkv")], "/电影": []})
    report = scanner(remote).scan([
        {"name": "a", "local": str(root_a), "remote": "/媒体库"},
        {"name": "b", "local": str(root_b), "remote": "/电影"},
    ], "115")
    assert report.valid == 1
    assert report.missing == 1


def test_dry_run_never_deletes(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    file = root / "Movie.strm"
    file.write_text("x", encoding="utf-8")
    report = scanner(MockRemote({"/媒体库": []})).scan([{"name": "x", "local": str(root), "remote": "/媒体库"}], "115")
    result = apply_groups(report.groups, dry_run=True, allow_delete=True)
    assert result.dry_run is True
    assert file.exists()


def test_idempotent_second_apply(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    file = root / "Movie.strm"
    file.write_text("x", encoding="utf-8")
    report = scanner(MockRemote({"/媒体库": []})).scan([{"name": "x", "local": str(root), "remote": "/媒体库"}], "115")
    first = apply_groups(report.groups, dry_run=False, allow_delete=True)
    assert first.deleted_files == 1
    second = apply_groups(report.groups, dry_run=False, allow_delete=True)
    assert second.already_missing == 1 or second.skipped == 1


def test_partial_episode_missing_only_one_episode(tmp_path: Path):
    root = tmp_path / "Show" / "Season 1"
    root.mkdir(parents=True)
    ep1 = root / "Show.S01E01.strm"
    ep2 = root / "Show.S01E02.strm"
    ep1.write_text("x", encoding="utf-8")
    ep2.write_text("x", encoding="utf-8")
    remote = MockRemote({
        "/媒体库/Show": [remote_dir("115", "/媒体库/Show/Season 1")],
        "/媒体库/Show/Season 1": [remote_file("115", "/媒体库/Show/Season 1/Show.S01E01.mkv")],
    })
    report = scanner(remote).scan([{"name": "x", "local": str(tmp_path / "Show"), "remote": "/媒体库/Show"}], "115")
    assert report.valid == 1
    assert report.missing == 1
    result = apply_groups(report.groups, dry_run=False, allow_delete=True)
    assert not ep2.exists()
    assert ep1.exists()


def test_strm_name_with_media_extension_matches_exact_remote(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.mkv.strm").write_text("x", encoding="utf-8")
    remote = MockRemote({"/媒体库": [remote_file("115", "/媒体库/Movie.mkv")]})
    report = scanner(remote).scan([{"name": "x", "local": str(root), "remote": "/媒体库"}], "115")
    assert report.valid == 1
    assert report.groups == []


def test_same_stem_multiple_remote_extensions_is_ambiguous(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    remote = MockRemote({"/媒体库": [
        remote_file("115", "/媒体库/Movie.mkv"),
        remote_file("115", "/媒体库/Movie.mp4"),
    ]})
    report = scanner(remote).scan([{"name": "x", "local": str(root), "remote": "/媒体库"}], "115")
    assert report.missing == 0
    assert report.groups == []
    assert report.skipped == 1


def test_cleanup_removes_only_newly_empty_nested_dirs_and_never_mapping_root(tmp_path: Path):
    root = tmp_path / "strm"
    media_dir = root / "电影" / "已失效影片"
    media_dir.mkdir(parents=True)
    (media_dir / "Movie.strm").write_text("x", encoding="utf-8")
    (media_dir / "Movie-mediainfo.json").write_text("{}", encoding="utf-8")
    report = scanner(MockRemote({"/媒体库": []})).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    result = apply_groups(report.groups, dry_run=False, allow_delete=True)

    assert result.deleted_files == 2
    assert result.deleted_dirs == 2
    assert not media_dir.exists()
    assert not (root / "电影").exists()
    assert root.is_dir()


def test_cleanup_preserves_directory_with_unrelated_file(tmp_path: Path):
    root = tmp_path / "strm"
    media_dir = root / "电影" / "影片"
    media_dir.mkdir(parents=True)
    (media_dir / "Movie.strm").write_text("x", encoding="utf-8")
    poster = media_dir / "poster.jpg"
    poster.write_bytes(b"keep")
    report = scanner(MockRemote({"/媒体库": []})).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    result = apply_groups(report.groups, dry_run=False, allow_delete=True)

    assert result.deleted_files == 1
    assert result.deleted_dirs == 0
    assert any(detail.get("status") == "kept_dir" for detail in result.details)
    assert poster.exists()
    assert media_dir.is_dir()


def test_cleanup_does_not_touch_preexisting_unrelated_empty_directory(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    historical_empty = root / "OldEmpty"
    historical_empty.mkdir()
    target_dir = root / "NewlyEmpty"
    target_dir.mkdir()
    (target_dir / "Movie.strm").write_text("x", encoding="utf-8")
    report = scanner(MockRemote({"/媒体库": []})).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    result = apply_groups(report.groups, dry_run=False, allow_delete=True)

    assert result.deleted_dirs == 1
    assert historical_empty.is_dir()
    assert not target_dir.exists()
    assert root.is_dir()


def test_cleanup_can_be_disabled_without_affecting_file_cleanup(tmp_path: Path):
    root = tmp_path / "strm"
    media_dir = root / "MovieFolder"
    media_dir.mkdir(parents=True)
    strm = media_dir / "Movie.strm"
    strm.write_text("x", encoding="utf-8")
    report = scanner(MockRemote({"/媒体库": []})).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    result = apply_groups(report.groups, dry_run=False, allow_delete=True, cleanup_empty_dirs=False)

    assert result.deleted_files == 1
    assert result.deleted_dirs == 0
    assert not strm.exists()
    assert media_dir.is_dir()


def test_dry_run_does_not_remove_files_or_directories(tmp_path: Path):
    root = tmp_path / "strm"
    media_dir = root / "MovieFolder"
    media_dir.mkdir(parents=True)
    strm = media_dir / "Movie.strm"
    strm.write_text("x", encoding="utf-8")
    report = scanner(MockRemote({"/媒体库": []})).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    result = apply_groups(report.groups, dry_run=True, allow_delete=True)

    assert result.dry_run is True
    assert result.deleted_dirs == 0
    assert strm.exists()
    assert media_dir.is_dir()


def test_quarantine_removes_source_dirs_only_after_successful_move(tmp_path: Path):
    root = tmp_path / "strm"
    media_dir = root / "MovieFolder"
    media_dir.mkdir(parents=True)
    (media_dir / "Movie.strm").write_text("x", encoding="utf-8")
    quarantine = tmp_path / "quarantine"
    report = scanner(MockRemote({"/媒体库": []})).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    result = apply_groups(
        report.groups,
        dry_run=False,
        allow_delete=True,
        quarantine_enabled=True,
        quarantine_root=str(quarantine),
    )

    assert result.quarantined_files == 1
    assert result.deleted_dirs == 1
    assert not media_dir.exists()
    assert (quarantine / "mapping-1" / "MovieFolder" / "Movie.strm").exists()
    assert root.is_dir()


def test_mapping_root_level_strm_is_removed_but_root_is_preserved(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    strm = root / "Movie.strm"
    strm.write_text("x", encoding="utf-8")
    report = scanner(MockRemote({"/媒体库": []})).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    result = apply_groups(report.groups, dry_run=False, allow_delete=True)

    assert result.deleted_files == 1
    assert result.deleted_dirs == 0
    assert not strm.exists()
    assert root.is_dir()


def test_directory_replaced_after_scan_is_not_removed(tmp_path: Path):
    root = tmp_path / "strm"
    media_dir = root / "MovieFolder"
    media_dir.mkdir(parents=True)
    strm = media_dir / "Movie.strm"
    strm.write_text("x", encoding="utf-8")
    report = scanner(MockRemote({"/媒体库": []})).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )
    moved = root / "OriginalFolder"
    media_dir.rename(moved)
    media_dir.mkdir()
    replacement = media_dir / "Movie.strm"
    replacement.write_text("x", encoding="utf-8")

    result = apply_groups(report.groups, dry_run=False, allow_delete=True)

    assert result.deleted_files == 0
    assert result.skipped >= 1
    assert replacement.exists()
    assert media_dir.is_dir()
    assert moved.is_dir()


def test_remote_dedupe_keeps_newest_and_deletes_only_older_on_explicit_apply(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("latest remote target", encoding="utf-8")
    older = remote_file("115", "/媒体库/Movie.mkv", fileid="101", modify_time=1000)
    newer = remote_file("115", "/媒体库/Movie.mkv", fileid="202", modify_time=2000)
    remote = MockRemote({"/媒体库": [older, newer]})

    report = scanner(remote, remote_dedupe_enabled=True).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    assert report.valid == 1
    assert report.missing == 0
    assert report.remote_duplicate_candidates == 1
    assert len(report.remote_groups) == 1
    assert report.remote_groups[0].retained.fileid == "202"
    preview = apply_remote_duplicates(report.remote_groups, remote, dry_run=True, allow_delete=True)
    assert preview.deleted_files == 0
    assert preview.details[0]["status"] == "would_delete_remote"
    assert remote.deleted == []

    result = apply_remote_duplicates(report.remote_groups, remote, dry_run=False, allow_delete=True)
    assert result.deleted_files == 1
    assert remote.deleted_ids == ["101"]
    assert "202" not in remote.deleted_ids

    repeated = apply_remote_duplicates(report.remote_groups, remote, dry_run=False, allow_delete=True)
    assert repeated.deleted_files == 0
    assert repeated.already_missing == 1
    assert remote.deleted_ids == ["101"]


def test_remote_dedupe_equal_modify_time_keeps_one_deterministically(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    file_202 = remote_file("115", "/媒体库/Movie.mkv", fileid="202", modify_time=100)
    file_101 = remote_file("115", "/媒体库/Movie.mkv", fileid="101", modify_time=100)
    remote = MockRemote({"/媒体库": [file_202, file_101]})

    report = scanner(remote, remote_dedupe_enabled=True).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    assert report.valid == 1
    assert report.remote_duplicate_candidates == 1
    assert len(report.remote_groups) == 1
    assert report.remote_groups[0].retained.fileid == "101"
    assert report.remote_groups[0].item.fileid == "202"
    assert "修改时间有相同候选" in report.remote_groups[0].reason

    result = apply_remote_duplicates(report.remote_groups, remote, dry_run=False, allow_delete=True)
    assert result.deleted_files == 1
    assert remote.deleted_ids == ["202"]
    assert "101" not in remote.deleted_ids


def test_remote_dedupe_keeps_different_media_extensions_as_ambiguous(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    remote = MockRemote({"/媒体库": [
        remote_file("115", "/媒体库/Movie.mkv", fileid="mkv", modify_time=100),
        remote_file("115", "/媒体库/Movie.mp4", fileid="mp4", modify_time=200),
    ]})

    report = scanner(remote, remote_dedupe_enabled=True).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    assert report.remote_groups == []
    assert report.remote_duplicate_candidates == 0
    assert report.skipped == 1
    assert remote.deleted == []
    assert "不同完整文件名" in report.details[0]["reason"]


def test_remote_dedupe_missing_timestamps_or_identity_keep_everything(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    cases = [
        [
            remote_file("115", "/媒体库/Movie.mkv", fileid="1", modify_time=None),
            remote_file("115", "/媒体库/Movie.mkv", fileid="2", modify_time=200),
        ],
        [
            remote_file("115", "/媒体库/Movie.mkv", fileid=None, modify_time=100),
            remote_file("115", "/媒体库/Movie.mkv", fileid="2", modify_time=200),
        ],
    ]
    for candidates in cases:
        remote = MockRemote({"/媒体库": candidates})
        report = scanner(remote, remote_dedupe_enabled=True).scan(
            [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
        )
        assert report.remote_groups == []
        assert report.skipped == 1
        assert report.missing == 0
        assert remote.deleted == []


def test_remote_delete_failure_is_skipped_and_not_retried_as_success(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    older = remote_file("115", "/媒体库/Movie.mkv", fileid="1", modify_time=100)
    newer = remote_file("115", "/媒体库/Movie.mkv", fileid="2", modify_time=200)

    class FailedDeleteRemote(MockRemote):
        def delete_file(self, item: RemoteItem):
            return False

    remote = FailedDeleteRemote({"/媒体库": [older, newer]})
    report = scanner(remote, remote_dedupe_enabled=True).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )
    result = apply_remote_duplicates(report.remote_groups, remote, dry_run=False, allow_delete=True)

    assert result.deleted_files == 0
    assert result.skipped == 1
    assert "未确认" in result.details[0]["reason"]


def test_remote_dedupe_skips_if_different_format_appears_after_scan(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    older = remote_file("115", "/媒体库/Movie.mkv", fileid="1", modify_time=100)
    newer = remote_file("115", "/媒体库/Movie.mkv", fileid="2", modify_time=200)
    remote = MockRemote({"/媒体库": [older, newer]})
    report = scanner(remote, remote_dedupe_enabled=True).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    remote.items["/媒体库"].append(remote_file("115", "/媒体库/Movie.mp4", fileid="3", modify_time=50))
    result = apply_remote_duplicates(report.remote_groups, remote, dry_run=False, allow_delete=True)

    assert result.deleted_files == 0
    assert result.skipped == 1
    assert remote.deleted_ids == []
    assert "不同完整文件名" in result.details[0]["reason"]


def test_remote_dedupe_rechecks_newest_identity_before_deleting(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    older = remote_file("115", "/媒体库/Movie.mkv", fileid="1", modify_time=100)
    scanned_newest = remote_file("115", "/媒体库/Movie.mkv", fileid="2", modify_time=200)
    remote = MockRemote({"/媒体库": [older, scanned_newest]})
    report = scanner(remote, remote_dedupe_enabled=True).scan(
        [{"name": "x", "local": str(root), "remote": "/媒体库"}], "115"
    )

    replacement_newest = remote_file("115", "/媒体库/Movie.mkv", fileid="3", modify_time=300)
    remote.items["/媒体库"] = [older, scanned_newest, replacement_newest]
    result = apply_remote_duplicates(report.remote_groups, remote, dry_run=False, allow_delete=True)

    assert result.deleted_files == 0
    assert result.skipped == 1
    assert remote.deleted_ids == []
    assert "身份已变化" in result.details[0]["reason"]


def test_manual_duplicate_group_is_available_when_auto_dedupe_is_disabled(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    first = remote_file("115", "/媒体库/Movie.mkv", fileid="first", modify_time=100)
    second = remote_file("115", "/媒体库/Movie.mkv", fileid="second", modify_time=200)
    remote = MockRemote({"/媒体库": [first, second]})

    report = scanner(remote).scan([
        {"name": "x", "local": str(root), "remote": "/媒体库"}
    ], "115")

    assert report.valid == 1
    assert report.skipped == 0
    assert len(report.manual_remote_groups) == 1
    group = report.manual_remote_groups[0]
    snapshot = report.as_dict()
    assert snapshot["manual_remote_duplicate_groups"] == 1
    assert {item["fileid"] for item in snapshot["manual_remote_groups"][0]["candidates"]} == {"first", "second"}

    result = apply_manual_remote_delete(group, ["first"], remote, allow_delete=True)

    assert result.deleted_files == 1
    assert remote.deleted_ids == ["first"]
    assert [item.fileid for item in remote.items["/媒体库"]] == ["second"]


def test_manual_duplicate_delete_requires_leaving_one_file(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    files = [
        remote_file("115", "/媒体库/Movie.mkv", fileid="a", modify_time=100),
        remote_file("115", "/媒体库/Movie.mkv", fileid="b", modify_time=200),
    ]
    remote = MockRemote({"/媒体库": files})
    group = scanner(remote).scan([
        {"name": "x", "local": str(root), "remote": "/媒体库"}
    ], "115").manual_remote_groups[0]

    result = apply_manual_remote_delete(group, ["a", "b"], remote, allow_delete=True)

    assert result.deleted_files == 0
    assert result.skipped == 1
    assert "至少必须保留一个" in result.details[0]["reason"]
    assert remote.deleted_ids == []


def test_manual_duplicate_delete_fails_closed_when_remote_recheck_fails(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    remote = MockRemote({"/媒体库": [
        remote_file("115", "/媒体库/Movie.mkv", fileid="a", modify_time=100),
        remote_file("115", "/媒体库/Movie.mkv", fileid="b", modify_time=200),
    ]})
    group = scanner(remote).scan([
        {"name": "x", "local": str(root), "remote": "/媒体库"}
    ], "115").manual_remote_groups[0]
    remote.fail = TimeoutError("timeout")

    result = apply_manual_remote_delete(group, ["a"], remote, allow_delete=True)

    assert result.deleted_files == 0
    assert result.skipped == 1
    assert remote.deleted_ids == []
    assert remote.items["/媒体库"]


def test_manual_duplicate_delete_rejects_stale_identity_and_unrelated_fileid(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Movie.strm").write_text("x", encoding="utf-8")
    first = remote_file("115", "/媒体库/Movie.mkv", fileid="a", modify_time=100)
    second = remote_file("115", "/媒体库/Movie.mkv", fileid="b", modify_time=200)
    remote = MockRemote({"/媒体库": [first, second]})
    group = scanner(remote).scan([
        {"name": "x", "local": str(root), "remote": "/媒体库"}
    ], "115").manual_remote_groups[0]

    invalid = apply_manual_remote_delete(group, ["other"], remote, allow_delete=True)
    assert invalid.deleted_files == 0
    assert invalid.skipped == 1
    assert remote.deleted_ids == []

    remote.items["/媒体库"] = [
        remote_file("115", "/媒体库/Movie.mkv", fileid="a", modify_time=101),
        second,
    ]
    stale = apply_manual_remote_delete(group, ["a"], remote, allow_delete=True)
    assert stale.deleted_files == 0
    assert stale.skipped == 1
    assert remote.deleted_ids == []


def test_manual_duplicate_normalizes_unicode_name_and_case(tmp_path: Path):
    root = tmp_path / "strm"
    root.mkdir()
    (root / "Café.strm").write_text("x", encoding="utf-8")
    remote = MockRemote({"/媒体库": [
        remote_file("115", "/媒体库/Café.mkv", fileid="composed", modify_time=100),
        remote_file("115", "/媒体库/CAFE\u0301.MKV", fileid="decomposed", modify_time=200),
    ]})

    report = scanner(remote).scan([
        {"name": "x", "local": str(root), "remote": "/媒体库"}
    ], "115")

    assert report.valid == 1
    assert len(report.manual_remote_groups) == 1
    assert report.manual_remote_groups[0].as_dict()["can_delete"] is True
