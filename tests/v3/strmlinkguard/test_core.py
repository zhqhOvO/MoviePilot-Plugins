from __future__ import annotations

from pathlib import Path

from strmlinkguard.core import (
    GuardError,
    GuardScanner,
    RemoteItem,
    RemoteUnknown,
    apply_groups,
)


class MockRemote:
    def __init__(self, items: dict[str, list[RemoteItem]], roots: dict[str, RemoteItem] | None = None, fail: Exception | None = None):
        self.items = items
        self.roots = roots or {}
        self.fail = fail

    def get_item_strict(self, storage: str, path: str):
        if self.fail:
            raise self.fail
        return self.roots.get(path, RemoteItem(storage, path, "dir", Path(path).name))

    def list_dir(self, item: RemoteItem):
        if self.fail:
            raise self.fail
        return self.items.get(item.path, [])


def remote_file(storage: str, path: str) -> RemoteItem:
    return RemoteItem(storage, path, "file", Path(path).name)


def remote_dir(storage: str, path: str) -> RemoteItem:
    return RemoteItem(storage, path, "dir", Path(path).name)


def scanner(remote: MockRemote) -> GuardScanner:
    return GuardScanner(remote, media_extensions=[".mkv", ".mp4"])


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
