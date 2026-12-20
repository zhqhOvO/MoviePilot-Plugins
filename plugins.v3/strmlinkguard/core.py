from __future__ import annotations

import errno
import fnmatch
import os
import stat
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Optional, Protocol, Sequence


class GuardError(RuntimeError):
    """安全扫描/清理错误。"""


class RemoteUnknown(GuardError):
    """远端视图无法证明完整；此状态绝不能用于删除。"""


class ScanCancelled(GuardError):
    pass


@dataclass(frozen=True)
class RemoteItem:
    storage: str
    path: str
    type: str
    name: str = ""
    fileid: Optional[str] = None
    # MoviePilot FileItem 原对象；核心测试可以不提供。
    native: Any = None


class RemoteStorage(Protocol):
    def get_item_strict(self, storage: str, path: str) -> Optional[RemoteItem]: ...
    def list_dir(self, item: RemoteItem) -> Optional[Sequence[RemoteItem]]: ...


@dataclass(frozen=True)
class FileStamp:
    path: str
    device: int
    inode: int
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class DeleteGroup:
    mapping_index: int
    mapping_name: str
    local_root: str
    relative_strm: str
    files: tuple[FileStamp, ...]
    reason: str


@dataclass
class ScanReport:
    scanned: int = 0
    valid: int = 0
    missing: int = 0
    skipped: int = 0
    excluded: int = 0
    unknown_mappings: int = 0
    groups: list[DeleteGroup] = field(default_factory=list)
    details: list[dict] = field(default_factory=list)

    def as_dict(self, detail_limit: int = 5000) -> dict:
        return {
            "scanned": self.scanned,
            "valid": self.valid,
            "missing": self.missing,
            "skipped": self.skipped,
            "excluded": self.excluded,
            "unknown_mappings": self.unknown_mappings,
            "candidate_groups": len(self.groups),
            "candidate_files": sum(len(group.files) for group in self.groups),
            "details_truncated": len(self.details) > detail_limit,
            "details": self.details[:detail_limit],
        }


@dataclass
class ApplyReport:
    deleted_files: int = 0
    deleted_strm: int = 0
    deleted_dirs: int = 0
    quarantined_files: int = 0
    already_missing: int = 0
    skipped: int = 0
    dry_run: bool = True
    details: list[dict] = field(default_factory=list)

    def as_dict(self, detail_limit: int = 5000) -> dict:
        return {
            "deleted_files": self.deleted_files,
            "deleted_strm": self.deleted_strm,
            "deleted_dirs": self.deleted_dirs,
            "quarantined_files": self.quarantined_files,
            "already_missing": self.already_missing,
            "skipped": self.skipped,
            "dry_run": self.dry_run,
            "details_truncated": len(self.details) > detail_limit,
            "details": self.details[:detail_limit],
        }


def normalize_component(value: str) -> str:
    """比较规范：Unicode NFC、大小写不敏感。"""
    return unicodedata.normalize("NFC", str(value)).casefold()


def normalize_remote_path(value: str) -> tuple[str, ...]:
    """把远端 POSIX/Windows 分隔符转换为安全组件；遇到 .. 直接拒绝。"""
    raw = str(value or "").replace("\\", "/")
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise GuardError(f"远端路径包含越界片段 ..：{value}")
        parts.append(unicodedata.normalize("NFC", part))
    return tuple(parts)


def _relative_parent_key(parts: Sequence[str]) -> str:
    return "/".join(normalize_component(part) for part in parts)


def local_relative_key(relative_path: str) -> tuple[str, str]:
    """STRM 配对键：相对目录 + 去掉末尾 .strm 后的逻辑文件名。"""
    parts = normalize_remote_path(relative_path)
    if not parts:
        raise GuardError("本地相对路径为空")
    filename = parts[-1]
    if not filename.casefold().endswith(".strm"):
        raise GuardError(f"不是 STRM 文件：{relative_path}")
    logical_name = filename[:-5]
    if not logical_name:
        raise GuardError(f"STRM 文件没有逻辑文件名：{relative_path}")
    return _relative_parent_key(parts[:-1]), normalize_component(logical_name)


def remote_relative_keys(relative_path: str) -> tuple[tuple[str, str], ...]:
    """远端媒体的候选键：完整文件名和去掉媒体扩展名后的 stem。"""
    parts = normalize_remote_path(relative_path)
    if not parts:
        raise GuardError("远端相对路径为空")
    filename = parts[-1]
    parent = _relative_parent_key(parts[:-1])
    full_key = normalize_component(filename)
    stem = PurePosixPath(filename).stem
    keys = [full_key]
    if stem and normalize_component(stem) != full_key:
        keys.append(normalize_component(stem))
    return tuple((parent, key) for key in keys)


# 保留一个简洁的公共名称，供外部测试/扩展使用；它表示 STRM 的逻辑键。
def normalized_relative_key(relative_path: str) -> tuple[str, str]:
    return local_relative_key(relative_path)


def _is_path_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def ensure_under_root(target: Path | str, root: Path | str, *, allow_missing: bool = False) -> Path:
    """校验目标位于 root 内，拒绝 ..、符号链接和解析后越界。"""
    root_abs = Path(root).absolute()
    target_abs = Path(target).absolute()
    if root_abs.is_symlink():
        raise GuardError(f"允许根目录本身是符号链接，拒绝操作：{root_abs}")
    root_real = root_abs.resolve(strict=True)
    try:
        relative = target_abs.relative_to(root_abs)
    except ValueError as exc:
        raise GuardError(f"目标不在允许根目录内：{target_abs}") from exc
    if not relative.parts:
        raise GuardError(f"不允许把根目录本身作为文件操作目标：{target_abs}")

    cursor = root_abs
    for part in relative.parts:
        cursor = cursor / part
        if os.path.lexists(cursor) and cursor.is_symlink():
            raise GuardError(f"路径经过符号链接，拒绝操作：{cursor}")
        if cursor.exists():
            resolved_component = cursor.resolve(strict=True)
            if not _is_path_under(resolved_component, root_real):
                raise GuardError(f"解析后的路径越出允许根目录：{resolved_component}")
        elif not allow_missing:
            raise FileNotFoundError(str(cursor))

    if target_abs.exists():
        resolved = target_abs.resolve(strict=True)
        if not _is_path_under(resolved, root_real):
            raise GuardError(f"解析后的目标越出允许根目录：{resolved}")
        return resolved
    if not allow_missing:
        raise FileNotFoundError(str(target_abs))

    # 允许目标文件尚不存在，但所有现有祖先仍需安全并位于 root 内。
    existing_parent = target_abs.parent
    while not existing_parent.exists():
        if existing_parent == existing_parent.parent:
            raise GuardError(f"找不到目标的现有父目录：{target_abs}")
        existing_parent = existing_parent.parent
    resolved_parent = existing_parent.resolve(strict=True)
    if not _is_path_under(resolved_parent, root_real):
        raise GuardError(f"目标父目录越出允许根目录：{resolved_parent}")
    return target_abs


def _stamp(path: Path, root: Path) -> FileStamp:
    safe = ensure_under_root(path, root)
    st = os.lstat(safe)
    if not stat.S_ISREG(st.st_mode):
        raise GuardError(f"目标不是普通文件：{safe}")
    return FileStamp(
        path=str(safe),
        device=int(st.st_dev),
        inode=int(st.st_ino),
        size=int(st.st_size),
        mtime_ns=int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
    )


def _stamp_matches(stamp: FileStamp, root: Path) -> bool:
    safe = ensure_under_root(stamp.path, root)
    st = os.lstat(safe)
    return (
        stat.S_ISREG(st.st_mode)
        and int(st.st_dev) == stamp.device
        and int(st.st_ino) == stamp.inode
        and int(st.st_size) == stamp.size
        and int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))) == stamp.mtime_ns
    )


def _directory_identity(path: Path, root: Path) -> tuple[int, int]:
    """Return the identity of a safe, in-root directory without following links."""
    safe = ensure_under_root(path, root)
    st = os.lstat(safe)
    if not stat.S_ISDIR(st.st_mode):
        raise GuardError(f"目标不是普通目录：{safe}")
    return int(st.st_dev), int(st.st_ino)


def _should_exclude(relative: str, patterns: Iterable[str]) -> bool:
    candidate = normalize_component(relative.replace("\\", "/").lstrip("/"))
    for pattern in patterns:
        pattern = pattern.strip()
        if not pattern:
            continue
        normalized = normalize_component(pattern.replace("\\", "/").lstrip("/"))
        if fnmatch.fnmatchcase(candidate, normalized):
            return True
    return False


def _walk_strm(root: Path, excludes: Sequence[str], report: ScanReport) -> list[tuple[Path, str]]:
    if root.is_symlink():
        raise GuardError(f"本地映射根目录是符号链接：{root}")
    root_real = root.resolve(strict=True)
    if not root_real.is_dir():
        raise GuardError(f"本地映射根目录不是目录：{root_real}")

    found: list[tuple[Path, str]] = []
    walk_errors: list[OSError] = []

    def onerror(exc: OSError) -> None:
        walk_errors.append(exc)

    for current, directories, filenames in os.walk(root_real, topdown=True, followlinks=False, onerror=onerror):
        current_path = Path(current)
        # 符号链接目录永不进入；其内容也不参与清理。
        directories[:] = [name for name in directories if not (current_path / name).is_symlink()]
        for filename in filenames:
            path = current_path / filename
            if path.suffix.casefold() != ".strm":
                continue
            try:
                safe = ensure_under_root(path, root_real)
                relative = safe.relative_to(root_real).as_posix()
                if _should_exclude(relative, excludes):
                    report.excluded += 1
                    report.details.append({"path": str(safe), "status": "excluded", "reason": "命中排除规则"})
                    continue
                found.append((safe, relative))
            except Exception as exc:
                report.skipped += 1
                report.details.append({"path": str(path), "status": "skipped", "reason": f"本地路径不安全或无法读取：{exc}"})
    if walk_errors:
        raise GuardError(f"本地目录遍历不完整：{walk_errors[0]}")
    return found


class GuardScanner:
    def __init__(
        self,
        remote: RemoteStorage,
        *,
        media_extensions: Iterable[str],
        sidecar_suffixes: Iterable[str] = ("-mediainfo.json", ".mediainfo.json"),
        exclude_patterns: Sequence[str] = (),
        stop_event: Optional[threading.Event] = None,
        progress: Optional[Callable[[str, int, int], None]] = None,
    ) -> None:
        self.remote = remote
        self.media_extensions = {
            ext.strip().casefold() if ext.strip().startswith(".") else "." + ext.strip().casefold()
            for ext in media_extensions
            if ext.strip()
        }
        self.sidecar_suffixes = tuple(str(suffix).strip() for suffix in sidecar_suffixes if str(suffix).strip())
        self.exclude_patterns = tuple(exclude_patterns)
        self.stop_event = stop_event or threading.Event()
        self.progress = progress
        if not self.media_extensions:
            raise GuardError("至少需要配置一种远端媒体文件扩展名")
        if not self.sidecar_suffixes:
            raise GuardError("mediainfo 配套文件规则不能为空")
        for suffix in self.sidecar_suffixes:
            if not suffix.casefold().endswith(".json") or "/" in suffix or "\\" in suffix:
                raise GuardError("mediainfo 规则必须是同目录文件名后缀，例如 -mediainfo.json")

    def _cancelled(self) -> None:
        if self.stop_event.is_set():
            raise ScanCancelled("任务已停止；未完成映射不会产生清理动作")

    def _remote_index(self, storage: str, remote_root: str) -> dict[tuple[str, str], list[RemoteItem]]:
        try:
            root_item = self.remote.get_item_strict(storage, remote_root)
        except Exception as exc:
            raise RemoteUnknown(f"远端根目录严格查询失败：{exc}") from exc
        if root_item is None:
            raise RemoteUnknown("远端映射根目录不存在或无法确认")
        if root_item.storage and root_item.storage != storage:
            raise RemoteUnknown("远端根目录返回了不同的存储实例")
        if root_item.type.casefold() not in {"dir", "directory", "folder"}:
            raise RemoteUnknown("远端映射根目录不是目录")

        index: dict[tuple[str, str], list[RemoteItem]] = {}
        visited: set[tuple[str, ...]] = set()
        pending = [root_item]
        root_parts = normalize_remote_path(remote_root)
        total_dirs = 0
        while pending:
            self._cancelled()
            folder = pending.pop()
            folder_parts = normalize_remote_path(folder.path)
            folder_key = tuple(normalize_component(p) for p in folder_parts)
            if folder_key in visited:
                raise RemoteUnknown(f"远端目录遍历出现循环或重名：{folder.path}")
            visited.add(folder_key)
            total_dirs += 1
            try:
                children = self.remote.list_dir(folder)
            except Exception as exc:
                raise RemoteUnknown(f"远端目录列举失败：{folder.path}：{exc}") from exc
            if children is None:
                raise RemoteUnknown(f"远端目录列举结果未知：{folder.path}")

            for child in children:
                self._cancelled()
                if not isinstance(child, RemoteItem):
                    raise RemoteUnknown(f"远端目录包含无法解析的条目：{folder.path}")
                if child.storage and child.storage != storage:
                    raise RemoteUnknown(f"远端条目属于不同存储实例：{child.path}")
                child_parts = normalize_remote_path(child.path)
                if len(child_parts) != len(folder_parts) + 1:
                    raise RemoteUnknown(f"远端目录返回非直接子项，无法确认遍历完整：{child.path}")
                if tuple(normalize_component(p) for p in child_parts[:-1]) != folder_key:
                    raise RemoteUnknown(f"远端条目路径与父目录不匹配：{child.path}")
                rel_parts = child_parts[len(root_parts) :]
                if not rel_parts:
                    raise RemoteUnknown(f"远端条目路径不在映射目录下：{child.path}")
                kind = child.type.casefold()
                if kind in {"dir", "directory", "folder"}:
                    pending.append(child)
                elif kind in {"file", "fileitem"}:
                    suffix = PurePosixPath(child_parts[-1]).suffix.casefold()
                    if suffix not in self.media_extensions:
                        continue
                    relative = "/".join(rel_parts)
                    for key in remote_relative_keys(relative):
                        index.setdefault(key, []).append(child)
                else:
                    raise RemoteUnknown(f"远端条目类型无法识别：{child.path} ({child.type})")
            if self.progress:
                self.progress("remote", total_dirs, total_dirs + len(pending))
        return index

    def scan(self, mappings: Sequence[dict], storage: str) -> ScanReport:
        report = ScanReport()
        if not mappings:
            raise GuardError("至少需要配置一组本地/远端目录映射")

        roots: list[tuple[Path, str, str, int, list[tuple[Path, str]]]] = []
        for index, mapping in enumerate(mappings):
            local_value = str(mapping.get("local", "")).strip()
            remote_value = str(mapping.get("remote", "")).strip()
            name = str(mapping.get("name") or f"映射 {index + 1}")
            if not local_value or not remote_value:
                raise GuardError(f"{name}：本地目录和远端目录都必须填写")
            remote_path = "/" + "/".join(normalize_remote_path(remote_value))
            local_root = Path(local_value).absolute()
            try:
                local_files = _walk_strm(local_root, self.exclude_patterns, report)
            except Exception as exc:
                report.unknown_mappings += 1
                report.skipped += 1
                report.details.append({"mapping": name, "status": "unknown", "reason": f"本地扫描不完整：{exc}"})
                continue
            roots.append((local_root.resolve(strict=True), remote_path, name, index, local_files))

        for i, (root_a, _, name_a, _, _) in enumerate(roots):
            for root_b, _, name_b, _, _ in roots[i + 1 :]:
                if _is_path_under(root_a, root_b) or _is_path_under(root_b, root_a):
                    raise GuardError(f"本地映射根目录重叠：{name_a} 与 {name_b}；为避免重复或越界操作，拒绝扫描")

        for local_root, remote_root, name, mapping_index, local_files in roots:
            self._cancelled()
            report.scanned += len(local_files)
            try:
                remote_index = self._remote_index(storage, remote_root)
            except ScanCancelled:
                raise
            except Exception as exc:
                report.unknown_mappings += 1
                report.skipped += len(local_files)
                report.details.append({"mapping": name, "status": "unknown", "reason": str(exc)})
                for path, relative in local_files:
                    report.details.append({"path": str(path), "status": "skipped", "reason": "远端映射状态未知，按 fail-closed 保留本地文件", "relative": relative})
                continue

            local_groups: dict[tuple[str, str], list[tuple[Path, str]]] = {}
            for path, relative in local_files:
                try:
                    key = local_relative_key(relative)
                except Exception as exc:
                    report.skipped += 1
                    report.details.append({"path": str(path), "status": "skipped", "reason": f"STRM 文件名无法规范化：{exc}", "relative": relative})
                    continue
                local_groups.setdefault(key, []).append((path, relative))

            for key, entries in local_groups.items():
                self._cancelled()
                if len(entries) != 1:
                    report.skipped += len(entries)
                    for path, relative in entries:
                        report.details.append({"path": str(path), "status": "skipped", "reason": "本地规范化路径重名，无法唯一配对", "relative": relative})
                    continue
                path, relative = entries[0]
                remote_matches = remote_index.get(key, [])
                if len(remote_matches) == 1:
                    report.valid += 1
                    continue
                if len(remote_matches) > 1:
                    report.skipped += 1
                    report.details.append({"path": str(path), "status": "skipped", "reason": "远端同相对目录下存在多个同名媒体候选，无法唯一配对", "relative": relative, "remote_candidates": [item.path for item in remote_matches]})
                    continue

                try:
                    stamps = [_stamp(path, local_root)]
                    for suffix in self.sidecar_suffixes:
                        sidecar = path.with_name(path.stem + suffix)
                        if os.path.lexists(sidecar):
                            stamps.append(_stamp(sidecar, local_root))
                    reason = "远端完整目录快照中不存在同相对目录、同规范化文件名的媒体文件"
                    group = DeleteGroup(
                        mapping_index=mapping_index,
                        mapping_name=name,
                        local_root=str(local_root),
                        relative_strm=relative,
                        files=tuple(stamps),
                        reason=reason,
                    )
                    report.groups.append(group)
                    report.missing += 1
                    report.details.append({"path": str(path), "status": "missing", "reason": reason, "relative": relative, "companions": [stamp.path for stamp in stamps[1:]]})
                except Exception as exc:
                    report.skipped += 1
                    report.details.append({"path": str(path), "status": "skipped", "reason": f"候选文件或配套文件无法安全确认：{exc}", "relative": relative})
        return report


def apply_groups(
    groups: Sequence[DeleteGroup],
    *,
    dry_run: bool,
    allow_delete: bool,
    quarantine_enabled: bool = False,
    quarantine_root: Optional[str] = None,
    cleanup_empty_dirs: bool = True,
    stop_event: Optional[threading.Event] = None,
) -> ApplyReport:
    report = ApplyReport(dry_run=bool(dry_run or not allow_delete))
    stop_event = stop_event or threading.Event()
    if report.dry_run:
        for group in groups:
            report.details.append({
                "path": group.relative_strm,
                "status": "would_delete",
                "reason": "演练模式或真实删除开关未显式开启",
                "files": [stamp.path for stamp in group.files],
            })
        return report

    quarantine_base: Optional[Path] = None
    if quarantine_enabled:
        if not quarantine_root:
            report.skipped += len(groups)
            report.details.append({"status": "skipped", "reason": "隔离模式已开启但隔离目录为空"})
            return report
        quarantine_candidate = Path(quarantine_root).absolute()
        if quarantine_candidate.exists() and quarantine_candidate.is_symlink():
            report.skipped += len(groups)
            report.details.append({"status": "skipped", "reason": "隔离目录是符号链接，拒绝移动"})
            return report
        for group in groups:
            source_root = Path(group.local_root).resolve(strict=True)
            if _is_path_under(quarantine_candidate, source_root) or _is_path_under(source_root, quarantine_candidate):
                report.skipped += len(groups)
                report.details.append({"status": "skipped", "reason": "隔离目录与本地映射根目录重叠"})
                return report
        quarantine_candidate.mkdir(parents=True, exist_ok=True)
        quarantine_base = quarantine_candidate.resolve(strict=True)

    # Only directories that contained a file actually moved/deleted are candidates.
    # Ancestors are considered only after their child directory was removed.
    candidate_dirs: dict[Path, tuple[Path, tuple[int, int]]] = {}

    for group in groups:
        if stop_event.is_set():
            report.skipped += 1
            report.details.append({"path": group.relative_strm, "status": "stopped", "reason": "收到停止请求"})
            break
        try:
            root = Path(group.local_root).resolve(strict=True)
            checked: list[tuple[FileStamp, Path]] = []
            for stamp in group.files:
                safe = ensure_under_root(stamp.path, root)
                if not _stamp_matches(stamp, root):
                    raise GuardError(f"文件在扫描后发生变化：{safe}")
                checked.append((stamp, safe))

            for stamp, source in checked:
                if stop_event.is_set():
                    report.skipped += 1
                    report.details.append({"path": stamp.path, "status": "stopped", "reason": "收到停止请求，未继续处理"})
                    break
                try:
                    if not _stamp_matches(stamp, root):
                        raise GuardError("文件在执行前发生变化")
                    parent_identity = _directory_identity(source.parent, root) if cleanup_empty_dirs and source.parent != root else None
                    if quarantine_base is not None:
                        relative = Path(stamp.path).absolute().relative_to(root)
                        destination = quarantine_base / f"mapping-{group.mapping_index + 1}" / relative
                        ensure_under_root(destination, quarantine_base, allow_missing=True)
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        safe_destination = ensure_under_root(destination, quarantine_base, allow_missing=True)
                        if safe_destination.exists():
                            raise GuardError(f"隔离目标已存在，拒绝覆盖：{safe_destination}")
                        source.rename(safe_destination)
                        report.quarantined_files += 1
                        if parent_identity is not None:
                            candidate_dirs[source.parent] = (root, parent_identity)
                        report.details.append({"path": str(source), "status": "quarantined", "reason": "按配置保留相对路径移动到隔离目录", "destination": str(safe_destination)})
                    else:
                        source.unlink()
                        report.deleted_files += 1
                        if parent_identity is not None:
                            candidate_dirs[source.parent] = (root, parent_identity)
                        if source.suffix.casefold() == ".strm":
                            report.deleted_strm += 1
                        report.details.append({"path": str(source), "status": "deleted", "reason": group.reason})
                except FileNotFoundError:
                    report.already_missing += 1
                    report.details.append({"path": stamp.path, "status": "already_missing", "reason": "目标在执行前已不存在，按幂等规则跳过"})
                except Exception as exc:
                    report.skipped += 1
                    report.details.append({"path": stamp.path, "status": "skipped", "reason": f"安全校验或文件操作失败：{exc}"})
        except Exception as exc:
            report.skipped += 1
            report.details.append({"path": group.relative_strm, "status": "skipped", "reason": f"整组文件未处理：{exc}"})

    if cleanup_empty_dirs and candidate_dirs:
        pending_dirs = set(candidate_dirs)
        while pending_dirs:
            if stop_event.is_set():
                report.details.append({"status": "stopped", "reason": "收到停止请求，未继续清理空目录"})
                break
            directory = max(pending_dirs, key=lambda item: len(item.parts))
            pending_dirs.remove(directory)
            root, expected_identity = candidate_dirs[directory]
            try:
                current_identity = _directory_identity(directory, root)
                if current_identity != expected_identity:
                    raise GuardError("目录在文件处理期间被替换，拒绝删除")
                os.rmdir(directory)  # 原子操作：非空目录只会失败，不会递归删除内容。
                report.deleted_dirs += 1
                report.details.append({"path": str(directory), "status": "deleted_dir", "reason": "本次处理移走/删除文件后目录为空"})
                if directory.parent != root and _is_path_under(directory.parent, root):
                    try:
                        parent_identity = _directory_identity(directory.parent, root)
                        candidate_dirs.setdefault(directory.parent, (root, parent_identity))
                        pending_dirs.add(directory.parent)
                    except Exception as exc:
                        report.details.append({"path": str(directory.parent), "status": "skipped", "reason": f"上级目录安全检查失败，保留目录：{exc}"})
            except FileNotFoundError:
                report.details.append({"path": str(directory), "status": "already_missing", "reason": "目录已不存在，未做额外处理"})
            except OSError as exc:
                if exc.errno in {errno.ENOTEMPTY, errno.EEXIST} or getattr(exc, "winerror", None) == 145:
                    report.details.append({"path": str(directory), "status": "kept_dir", "reason": "目录仍含有文件或子目录，予以保留"})
                else:
                    report.skipped += 1
                    report.details.append({"path": str(directory), "status": "skipped", "reason": f"空目录清理失败，目录已保留：{exc}"})
            except Exception as exc:
                report.skipped += 1
                report.details.append({"path": str(directory), "status": "skipped", "reason": f"空目录安全检查失败，目录已保留：{exc}"})
    return report
