from __future__ import annotations

import errno
import fnmatch
import hashlib
import math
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
    # 以下字段均来自 MoviePilot 公共 FileItem 字段，不读取 115 私有接口。
    size: Optional[int] = None
    modify_time: Optional[float] = None
    modify_time_ns: Optional[int] = None
    parent_fileid: Optional[str] = None


class RemoteStorage(Protocol):
    def get_item_strict(self, storage: str, path: str) -> Optional[RemoteItem]: ...
    def list_dir(self, item: RemoteItem) -> Optional[Sequence[RemoteItem]]: ...
    def delete_file(self, item: RemoteItem) -> Optional[bool]: ...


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


@dataclass(frozen=True)
class RemoteDeleteCandidate:
    """由完整远端目录快照确认、可选删除的较旧重复媒体。"""

    mapping_index: int
    mapping_name: str
    storage: str
    key: tuple[str, str]
    item: RemoteItem
    retained: RemoteItem
    reason: str


@dataclass(frozen=True)
class RemoteDuplicateGroup:
    """同一远端父目录下名称完全相同的媒体候选，供用户逐文件选择。"""

    group_id: str
    mapping_index: int
    mapping_name: str
    storage: str
    key: tuple[str, str]
    relative_strm: str
    candidates: tuple[RemoteItem, ...]

    def as_dict(self) -> dict:
        return {
            "group_id": self.group_id,
            "mapping_index": self.mapping_index,
            "mapping_name": self.mapping_name,
            "relative_strm": self.relative_strm,
            "remote_directory": _remote_parent_path(self.candidates[0].path) if self.candidates else "",
            "name": self.candidates[0].name if self.candidates else "",
            "can_delete": (
                len(self.candidates) >= 2
                and all(str(item.fileid or "").strip() for item in self.candidates)
                and len({str(item.fileid or "").strip() for item in self.candidates}) == len(self.candidates)
            ),
            "candidates": [
                {
                    "storage": item.storage,
                    "path": item.path,
                    "name": item.name or Path(item.path).name,
                    "fileid": item.fileid,
                    "size": item.size,
                    "modify_time": item.modify_time,
                    "modify_time_ns": item.modify_time_ns,
                }
                for item in self.candidates
            ],
        }


@dataclass
class ScanReport:
    scanned: int = 0
    valid: int = 0
    missing: int = 0
    skipped: int = 0
    excluded: int = 0
    unknown_mappings: int = 0
    remote_duplicate_groups: int = 0
    remote_duplicate_candidates: int = 0
    groups: list[DeleteGroup] = field(default_factory=list)
    remote_groups: list[RemoteDeleteCandidate] = field(default_factory=list)
    manual_remote_groups: list[RemoteDuplicateGroup] = field(default_factory=list)
    details: list[dict] = field(default_factory=list)

    def as_dict(self, detail_limit: int = 5000) -> dict:
        return {
            "scanned": self.scanned,
            "valid": self.valid,
            "missing": self.missing,
            "skipped": self.skipped,
            "excluded": self.excluded,
            "unknown_mappings": self.unknown_mappings,
            "remote_duplicate_groups": self.remote_duplicate_groups,
            "remote_duplicate_candidates": self.remote_duplicate_candidates,
            "manual_remote_duplicate_groups": len(self.manual_remote_groups),
            "manual_remote_groups_truncated": len(self.manual_remote_groups) > detail_limit,
            "manual_remote_groups": [group.as_dict() for group in self.manual_remote_groups[:detail_limit]],
            "candidate_groups": len(self.groups),
            "candidate_files": sum(len(group.files) for group in self.groups),
            "remote_candidate_files": len(self.remote_groups),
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
    # 远端重复文件单独统计，避免把它们与本地 STRM 清理混淆。
    remote_deleted_files: int = 0
    remote_already_missing: int = 0
    remote_skipped: int = 0
    remote_dry_run: bool = True
    remote_candidate_files: int = 0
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
            "remote_deleted_files": self.remote_deleted_files,
            "remote_already_missing": self.remote_already_missing,
            "remote_skipped": self.remote_skipped,
            "remote_dry_run": self.remote_dry_run,
            "remote_candidate_files": self.remote_candidate_files,
            "details_truncated": len(self.details) > detail_limit,
            "details": self.details[:detail_limit],
        }



@dataclass
class RemoteApplyReport:
    deleted_files: int = 0
    already_missing: int = 0
    skipped: int = 0
    dry_run: bool = True
    details: list[dict] = field(default_factory=list)

    def as_dict(self, detail_limit: int = 5000) -> dict:
        return {
            "deleted_files": self.deleted_files,
            "already_missing": self.already_missing,
            "skipped": self.skipped,
            "dry_run": self.dry_run,
            "candidate_files": sum(
                1 for detail in self.details if detail.get("status") == "would_delete_remote"
            ),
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


def _remote_parent_path(value: str) -> str:
    raw_parts = [part for part in str(value or "").replace("\\", "/").split("/") if part not in ("", ".")]
    normalize_remote_path(value)  # also rejects traversal components
    parent = raw_parts[:-1]
    return "/" + "/".join(parent) if parent else "/"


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
        remote_dedupe_enabled: bool = False,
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
        self.remote_dedupe_enabled = bool(remote_dedupe_enabled)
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

    @staticmethod
    def _remote_identity(item: RemoteItem) -> tuple[str, str | tuple[str, ...]]:
        fileid = str(item.fileid or "").strip()
        if fileid:
            return "fileid", fileid
        return "path", tuple(normalize_component(part) for part in normalize_remote_path(item.path))

    @classmethod
    def _unique_remote_matches(cls, matches: Sequence[RemoteItem]) -> list[RemoteItem]:
        unique: list[RemoteItem] = []
        seen: set[tuple[str, str | tuple[str, ...]]] = set()
        for item in matches:
            identity = cls._remote_identity(item)
            if identity in seen:
                continue
            seen.add(identity)
            unique.append(item)
        return unique

    @staticmethod
    def _manual_group_id(
        mapping_index: int, mapping_name: str, relative_strm: str, key: tuple[str, str], candidates: Sequence[RemoteItem]
    ) -> str:
        identities = sorted(
            str(item.fileid or "path:" + "/".join(normalize_component(part) for part in normalize_remote_path(item.path)))
            for item in candidates
        )
        raw = "\0".join((str(mapping_index), mapping_name, relative_strm, key[0], key[1], *identities))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    @staticmethod
    def _modified_time_ns(item: RemoteItem) -> Optional[int]:
        """将 MoviePilot 公共修改时间转换为可稳定比较的纳秒整数。"""
        if item.modify_time_ns is not None:
            try:
                return int(item.modify_time_ns)
            except (TypeError, ValueError, OverflowError):
                return None
        if item.modify_time is None:
            return None
        try:
            value = float(item.modify_time)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(value):
            return None
        return int(round(value * 1_000_000_000))

    @classmethod
    def _newest_remote_item(
        cls, matches: Sequence[RemoteItem]
    ) -> tuple[Optional[RemoteItem], list[RemoteItem], str]:
        unique = cls._unique_remote_matches(matches)
        if len(unique) < 2:
            return (unique[0] if unique else None), [], ""
        if any(not str(item.fileid or "").strip() for item in unique):
            return None, [], "远端重复候选缺少 fileid，无法安全确认身份"
        timestamps = [(item, cls._modified_time_ns(item)) for item in unique]
        if any(timestamp is None for _, timestamp in timestamps):
            return None, [], "远端重复候选缺少可比较的修改时间，无法判断哪个文件较新"
        # 修改时间相同时按 fileid 做稳定决胜：任意保留一个即可，但稳定选择
        # 可避免每次扫描轮换保留对象，便于重复执行和删除前复核。
        ordered = sorted(timestamps, key=lambda pair: (-int(pair[1]), str(pair[0].fileid)))
        newest = ordered[0][0]
        time_values = [int(timestamp) for _, timestamp in timestamps]
        selection_note = "修改时间有相同候选，已按 fileid 稳定选择保留项" if len(set(time_values)) != len(time_values) else ""
        return newest, [item for item, _ in ordered[1:]], selection_note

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

        remote_candidate_seen: set[tuple[str, str]] = set()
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
                remote_matches = self._unique_remote_matches(remote_index.get(key, []))
                if len(remote_matches) == 1:
                    report.valid += 1
                    continue
                if len(remote_matches) > 1:
                    normalized_names = {
                        normalize_component(item.name or Path(item.path).name)
                        for item in remote_matches
                    }
                    if len(normalized_names) != 1:
                        report.skipped += 1
                        report.details.append({
                            "path": str(path),
                            "status": "skipped",
                            "reason": "远端匹配到不同完整文件名（可能是不同格式），无法确认属于同一重复文件，全部保留",
                            "relative": relative,
                            "remote_candidates": [item.path for item in remote_matches],
                        })
                        continue
                    group_id = self._manual_group_id(mapping_index, name, relative, key, remote_matches)
                    manual_group = RemoteDuplicateGroup(
                        group_id=group_id, mapping_index=mapping_index, mapping_name=name, storage=storage,
                        key=key, relative_strm=relative, candidates=tuple(remote_matches),
                    )
                    report.manual_remote_groups.append(manual_group)
                    report.remote_duplicate_groups += 1
                    if not self.remote_dedupe_enabled:
                        report.valid += 1
                        report.details.append({
                            "path": str(path), "status": "remote_duplicate",
                            "reason": "远端同目录存在多个同名媒体；未启用自动去重，可在重复文件列表中手动勾选要删除的文件",
                            "relative": relative, "remote_candidates": [item.path for item in remote_matches],
                            "manual_group_id": group_id,
                        })
                        continue
                    retained, older, reason = self._newest_remote_item(remote_matches)
                    if retained is None:
                        report.skipped += 1
                        report.details.append({"path": str(path), "status": "skipped", "reason": reason + "；可在重复文件列表中手动选择具体文件", "relative": relative, "remote_candidates": [item.path for item in remote_matches], "manual_group_id": group_id})
                        continue
                    report.valid += 1
                    dedupe_reason = f"远端同相对目录下存在 {len(remote_matches)} 个同名媒体，按修改时间保留最新文件：{retained.path}"
                    if reason:
                        dedupe_reason += f"；{reason}"
                    report.details.append({
                        "path": str(path),
                        "status": "remote_duplicate",
                        "reason": dedupe_reason,
                        "relative": relative,
                        "remote_retained": retained.path,
                        "remote_candidates": [item.path for item in remote_matches],
                        "remote_delete_candidates": [item.path for item in older],
                        "manual_group_id": group_id,
                    })
                    for older_item in older:
                        identity = str(older_item.fileid or "").strip()
                        if not identity or (storage, identity) in remote_candidate_seen:
                            continue
                        remote_candidate_seen.add((storage, identity))
                        report.remote_duplicate_candidates += 1
                        report.remote_groups.append(RemoteDeleteCandidate(
                            mapping_index=mapping_index,
                            mapping_name=name,
                            storage=storage,
                            key=key,
                            item=older_item,
                            retained=retained,
                            reason=dedupe_reason,
                        ))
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
                "reason": "预览模式或本地真实清理开关未开启",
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



def apply_remote_duplicates(
    candidates: Sequence[RemoteDeleteCandidate],
    remote: RemoteStorage,
    *,
    dry_run: bool,
    allow_delete: bool,
    stop_event: Optional[threading.Event] = None,
) -> RemoteApplyReport:
    """按扫描快照删除远端较旧重复媒体；任何身份或请求异常都只跳过。"""
    report = RemoteApplyReport(dry_run=bool(dry_run or not allow_delete))
    stop_event = stop_event or threading.Event()
    if report.dry_run:
        for candidate in candidates:
            report.details.append({
                "path": candidate.item.path,
                "status": "would_delete_remote",
                "reason": "预览模式或远端真实删除开关未开启",
                "retained": candidate.retained.path,
                "mapping": candidate.mapping_name,
            })
        return report

    for candidate in candidates:
        if stop_event.is_set():
            report.details.append({"status": "stopped", "reason": "收到停止请求，未继续处理远端重复文件"})
            break
        item = candidate.item
        try:
            if not str(item.fileid or "").strip() or not str(candidate.retained.fileid or "").strip():
                raise GuardError("远端候选或最新保留文件缺少 fileid，拒绝删除")
            parent_path = Path(item.path).parent.as_posix() or "/"
            parent = remote.get_item_strict(candidate.storage, parent_path)
            if parent is None or parent.type.casefold() not in {"dir", "directory", "folder"}:
                raise GuardError(f"删除前无法确认远端父目录：{parent_path}")
            if parent.storage and parent.storage != candidate.storage:
                raise GuardError("删除前父目录存储身份不一致")
            children = remote.list_dir(parent)
            if children is None:
                raise GuardError(f"删除前无法完整列举远端父目录：{parent_path}")
            logical_matches = [
                child for child in children
                if child.type.casefold() in {"file", "fileitem"}
                and any(
                    name_key == candidate.key[1]
                    for _, name_key in remote_relative_keys(child.name or Path(child.path).name)
                )
            ]
            expected_name = normalize_component(item.name or Path(item.path).name)
            if any(normalize_component(child.name or Path(child.path).name) != expected_name for child in logical_matches):
                raise GuardError("远端新增了不同完整文件名的候选（可能是不同格式），为安全起见全部保留")
            relevant = logical_matches
            newest_now, _, reason_now = GuardScanner._newest_remote_item(relevant)
            if newest_now is None:
                raise GuardError(reason_now or "删除前无法唯一判定最新远端文件")
            if str(newest_now.fileid or "") != str(candidate.retained.fileid or ""):
                raise GuardError("远端最新文件身份已变化，请重新扫描后再处理；本次保留所有文件")
            current_old = [child for child in relevant if str(child.fileid or "") == str(item.fileid)]
            if not current_old:
                report.already_missing += 1
                report.details.append({
                    "path": item.path,
                    "status": "remote_already_missing",
                    "reason": "远端较旧文件已不存在，最新文件仍在，按幂等规则跳过",
                    "retained": candidate.retained.path,
                })
                continue
            if len(current_old) != 1:
                raise GuardError("待删除的旧文件身份不唯一，拒绝删除")
            refreshed_old = current_old[0]
            if refreshed_old.path != item.path:
                raise GuardError("待删除文件路径已变化，拒绝删除")
            if item.size is not None and refreshed_old.size != item.size:
                raise GuardError("待删除文件大小已变化，拒绝删除")
            old_time = GuardScanner._modified_time_ns(item)
            current_old_time = GuardScanner._modified_time_ns(refreshed_old)
            if old_time is None or current_old_time != old_time:
                raise GuardError("待删除文件修改时间已变化或无法确认，拒绝删除")
            if str(refreshed_old.fileid) == str(newest_now.fileid):
                raise GuardError("待删除文件已成为最新文件，拒绝删除")
            result = remote.delete_file(refreshed_old)
            if result is None:
                report.already_missing += 1
                report.details.append({
                    "path": item.path,
                    "status": "remote_already_missing",
                    "reason": "远端文件在执行前已不存在，按幂等规则跳过",
                    "retained": candidate.retained.path,
                })
            elif result is True:
                report.deleted_files += 1
                report.details.append({
                    "path": item.path,
                    "status": "remote_deleted",
                    "reason": candidate.reason,
                    "retained": candidate.retained.path,
                })
            else:
                raise GuardError("StorageChain 未确认远端删除成功")
        except ScanCancelled:
            raise
        except FileNotFoundError:
            report.already_missing += 1
            report.details.append({
                "path": item.path,
                "status": "remote_already_missing",
                "reason": "远端文件在执行前已不存在，按幂等规则跳过",
                "retained": candidate.retained.path,
            })
        except Exception as exc:
            report.skipped += 1
            report.details.append({
                "path": item.path,
                "status": "skipped",
                "reason": f"远端文件未删除，已保留：{exc}",
                "retained": candidate.retained.path,
            })
    return report


def apply_manual_remote_delete(
    group: RemoteDuplicateGroup,
    selected_fileids: Sequence[str],
    remote: RemoteStorage,
    *,
    allow_delete: bool,
    stop_event: Optional[threading.Event] = None,
    progress: Optional[Callable[[int, int], None]] = None,
) -> RemoteApplyReport:
    """只删除用户明确勾选的远端 fileid；每次删除前重新确认父目录与身份。"""
    stop_event = stop_event or threading.Event()
    report = RemoteApplyReport(dry_run=not allow_delete)
    selected = [str(fileid).strip() for fileid in selected_fileids if str(fileid).strip()]
    candidate_ids = [str(item.fileid or "").strip() for item in group.candidates]
    if not allow_delete:
        report.skipped = 1
        report.details.append({"group_id": group.group_id, "status": "skipped", "reason": "未开启允许删除远端重复文件"})
        return report
    if len(group.candidates) < 2 or any(not fileid for fileid in candidate_ids) or len(set(candidate_ids)) != len(candidate_ids):
        report.skipped = 1
        report.details.append({"group_id": group.group_id, "status": "skipped", "reason": "扫描结果缺少唯一 fileid，不能安全地手动删除"})
        return report
    if not selected or len(set(selected)) != len(selected) or not set(selected).issubset(set(candidate_ids)):
        report.skipped = 1
        report.details.append({"group_id": group.group_id, "status": "skipped", "reason": "所选文件不属于本次扫描的重复组，或选择内容无效"})
        return report
    if len(selected) >= len(candidate_ids):
        report.skipped = 1
        report.details.append({"group_id": group.group_id, "status": "skipped", "reason": "至少必须保留一个远端文件；本组未执行删除"})
        return report

    first = group.candidates[0]
    parent_parts = normalize_remote_path(first.path)[:-1]
    parent_path = _remote_parent_path(first.path)
    expected_name = normalize_component(first.name or Path(first.path).name)
    expected_ids = set(candidate_ids)
    selected_set = set(selected)
    snapshot_by_id = {str(item.fileid): item for item in group.candidates}

    for processed, fileid in enumerate(selected, start=1):
        if stop_event.is_set():
            report.skipped += 1
            report.details.append({"group_id": group.group_id, "fileid": fileid, "status": "stopped", "reason": "收到停止请求；未继续删除"})
            break
        snapshot = snapshot_by_id[fileid]
        try:
            if snapshot.storage and snapshot.storage != group.storage:
                raise GuardError("扫描候选存储身份与映射不一致")
            if normalize_remote_path(snapshot.path)[:-1] != parent_parts:
                raise GuardError("扫描候选不在同一远端目录，拒绝删除")
            parent = remote.get_item_strict(group.storage, parent_path)
            if parent is None or parent.type.casefold() not in {"dir", "directory", "folder"}:
                raise GuardError(f"删除前无法确认远端父目录：{parent_path}")
            if parent.storage and parent.storage != group.storage:
                raise GuardError("删除前父目录存储身份不一致")
            children = remote.list_dir(parent)
            if children is None:
                raise GuardError(f"删除前无法完整列举远端父目录：{parent_path}")
            same_name = [
                child for child in children
                if child.type.casefold() in {"file", "fileitem"}
                and normalize_component(child.name or Path(child.path).name) == expected_name
            ]
            current_by_id: dict[str, RemoteItem] = {}
            for child in same_name:
                child_id = str(child.fileid or "").strip()
                if not child_id:
                    raise GuardError("同名远端文件缺少 fileid，无法区分候选")
                if child_id in current_by_id:
                    raise GuardError("同名远端文件 fileid 不唯一，拒绝删除")
                current_by_id[child_id] = child
            current_ids = set(current_by_id)
            if not current_ids.issubset(expected_ids):
                raise GuardError("扫描后远端新增了同名文件，请重新扫描并选择；本次保留文件")
            if not (current_ids - selected_set):
                raise GuardError("当前远端目录无法确认有未选择的保留文件；本次保留文件")
            current = current_by_id.get(fileid)
            if current is None:
                report.already_missing += 1
                report.details.append({"group_id": group.group_id, "fileid": fileid, "path": snapshot.path, "status": "remote_already_missing", "reason": "用户勾选的远端文件已不存在，按幂等规则跳过"})
                continue
            if current.storage and current.storage != group.storage:
                raise GuardError("待删除文件属于不同存储实例")
            if current.path != snapshot.path:
                raise GuardError("待删除文件路径已变化，拒绝删除")
            if snapshot.size is not None and current.size != snapshot.size:
                raise GuardError("待删除文件大小已变化，拒绝删除")
            old_time = GuardScanner._modified_time_ns(snapshot)
            current_time = GuardScanner._modified_time_ns(current)
            if old_time is not None and current_time != old_time:
                raise GuardError("待删除文件修改时间已变化，拒绝删除")
            deleted = remote.delete_file(current)
            if deleted is True:
                report.deleted_files += 1
                report.details.append({"group_id": group.group_id, "fileid": fileid, "path": current.path, "status": "remote_deleted", "reason": "按用户选择删除；同名组内至少保留一个其他文件"})
            elif deleted is None:
                report.already_missing += 1
                report.details.append({"group_id": group.group_id, "fileid": fileid, "path": current.path, "status": "remote_already_missing", "reason": "删除前远端文件已不存在，按幂等规则跳过"})
            else:
                raise GuardError("StorageChain 未确认远端删除成功")
        except ScanCancelled as exc:
            report.skipped += 1
            report.details.append({"group_id": group.group_id, "fileid": fileid, "path": snapshot.path, "status": "stopped", "reason": f"收到停止请求；当前远端操作未确认完成：{exc}"})
            break
        except FileNotFoundError:
            report.already_missing += 1
            report.details.append({"group_id": group.group_id, "fileid": fileid, "path": snapshot.path, "status": "remote_already_missing", "reason": "远端文件已不存在，按幂等规则跳过"})
        except Exception as exc:
            report.skipped += 1
            report.details.append({"group_id": group.group_id, "fileid": fileid, "path": snapshot.path, "status": "skipped", "reason": f"远端文件未删除，已保留：{exc}"})
        finally:
            if progress:
                progress(processed, len(selected))
    return report
