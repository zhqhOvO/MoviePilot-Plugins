from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from apscheduler.triggers.cron import CronTrigger
from app.chain.storage import StorageChain
from app.schemas.file import FileItem
from app.schemas.types import MessageType
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.services import StorageHelper

from .core import (
    ApplyReport, GuardError, GuardScanner, RemoteDuplicateGroup, RemoteItem, ScanCancelled,
    apply_groups, apply_manual_remote_delete, apply_remote_duplicates,
)
from .notifications import DEFAULT_NOTIFICATION_TEMPLATE, format_notification


DEFAULT_MAPPINGS = [{"name": "主媒体库", "local": "/strm", "remote": "/媒体库"}]
DEFAULT_EXTENSIONS = ".mkv,.mp4,.avi,.m4v,.mov,.wmv,.mpg,.mpeg,.ts,.m2ts,.webm,.flv,.iso"
DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "storage_id": "",
    "mappings_json": json.dumps(DEFAULT_MAPPINGS, ensure_ascii=False, indent=2),
    "allow_delete": False,
    "media_extensions": DEFAULT_EXTENSIONS,
    "sidecar_suffixes": "-mediainfo.json,.mediainfo.json",
    "exclude_rules": "",
    "schedule_enabled": True,
    "schedule_cron": "0 3 * * *",
    "cleanup_empty_dirs": True,
    "remote_dedupe_enabled": False,
    "remote_allow_delete": False,
    "notification_template": DEFAULT_NOTIFICATION_TEMPLATE,
    "notify": False,
}


class _MoviePilotRemoteStorage:
    """只通过 MoviePilot StorageChain 访问存储，不读取 Cookie、不发私有 115 请求。"""

    def __init__(self, stop_event: Optional[threading.Event] = None, retries: int = 2) -> None:
        self._chain = StorageChain()
        self._stop_event = stop_event or threading.Event()
        self._retries = max(0, int(retries))

    def _call_with_retry(self, operation: str, func: Any, *, none_is_unknown: bool = False) -> Any:
        last_error: Optional[Exception] = None
        for attempt in range(self._retries + 1):
            if self._stop_event.is_set():
                raise ScanCancelled("任务已停止；未完成远端请求不会继续")
            try:
                value = func()
                if value is None and none_is_unknown and attempt < self._retries:
                    delay = min(2 ** attempt, 8)
                    if self._stop_event.wait(delay):
                        raise ScanCancelled("任务已停止；未完成远端请求不会继续")
                    continue
                return value
            except ScanCancelled:
                raise
            except Exception as exc:
                last_error = exc
                if attempt >= self._retries:
                    raise
                delay = min(2 ** attempt, 8)
                logger.warning("StrmLinkGuard %s 失败，第 %d/%d 次重试：%s", operation, attempt + 1, self._retries, exc)
                if self._stop_event.wait(delay):
                    raise ScanCancelled("任务已停止；未完成远端请求不会继续")
        if last_error:
            raise last_error
        return None

    @staticmethod
    def _convert(item: Any) -> Optional[RemoteItem]:
        if item is None:
            return None
        path = str(getattr(item, "path", "") or "")
        if not path:
            raise GuardError("StorageChain 返回的 FileItem 没有 path")
        item_type = str(getattr(item, "type", "") or "").casefold()
        if item_type not in {"file", "dir", "directory", "folder"}:
            raise GuardError(f"StorageChain 返回了无法识别的 FileItem.type：{item_type!r}")
        modify_time = getattr(item, "modify_time", None)
        modify_time_ns = getattr(item, "modify_time_ns", None)
        size = getattr(item, "size", None)
        parent_fileid = str(getattr(item, "parent_fileid", "") or "") or None
        try:
            size = int(size) if size is not None else None
        except (TypeError, ValueError, OverflowError):
            size = None
        try:
            modify_time = float(modify_time) if modify_time is not None else None
        except (TypeError, ValueError, OverflowError):
            modify_time = None
        try:
            modify_time_ns = int(modify_time_ns) if modify_time_ns is not None else None
        except (TypeError, ValueError, OverflowError):
            modify_time_ns = None
        return RemoteItem(
            storage=str(getattr(item, "storage", "") or ""),
            path=path,
            type=item_type,
            name=str(getattr(item, "name", "") or Path(path).name),
            fileid=str(getattr(item, "fileid", "") or "") or None,
            native=item,
            size=size,
            modify_time=modify_time,
            modify_time_ns=modify_time_ns,
            parent_fileid=parent_fileid,
        )

    def get_item_strict(self, storage: str, path: str) -> Optional[RemoteItem]:
        # 这是 MoviePilot v3 StorageChain 的严格查询签名：storage + Path。
        item = self._call_with_retry(
            "远端严格查询",
            lambda: self._chain.get_file_item_strict(storage=storage, path=Path(path)),
        )
        return self._convert(item)

    def list_dir(self, item: RemoteItem) -> Optional[list[RemoteItem]]:
        native = item.native
        if native is None:
            native = FileItem(
                storage=item.storage,
                path=Path(item.path).as_posix(),
                type=item.type,
                name=item.name,
                fileid=item.fileid,
            )
        # 对目录缺少 fileid 的情况再做一次严格查询；避免提供方把查询失败伪装为空目录。
        if str(getattr(native, "type", "") or "").casefold() == "dir" and not getattr(native, "fileid", None):
            refreshed = self._call_with_retry(
                "目录严格查询",
                lambda: self._chain.get_file_item_strict(storage=item.storage, path=Path(item.path)),
            )
            if refreshed is None:
                raise GuardError(f"目录严格查询确认不存在：{item.path}")
            native = refreshed
        children = self._call_with_retry(
            "目录列举",
            lambda: self._chain.list_files(native, recursion=False),
            none_is_unknown=True,
        )
        # None 表示重试后仍没有可确认的提供方结果；空列表才表示完整空目录。
        if children is None:
            return None
        result: list[RemoteItem] = []
        for child in children:
            converted = self._convert(child)
            if converted is None:
                raise GuardError(f"StorageChain 返回空的远端条目：{item.path}")
            result.append(converted)
        return result

    def delete_file(self, item: RemoteItem) -> Optional[bool]:
        """按 fileid 二次核验后调用 MoviePilot 的单文件删除入口。"""
        if item.type.casefold() not in {"file", "fileitem"}:
            raise GuardError(f"远端候选不是文件，拒绝删除：{item.path}")
        if not item.fileid:
            raise GuardError(f"远端候选没有 fileid，拒绝删除：{item.path}")

        parent_path = Path(item.path).parent
        parent_native = FileItem(
            storage=item.storage,
            path=parent_path.as_posix() or "/",
            type="dir",
            name=parent_path.name or "/",
            fileid=item.parent_fileid,
        )
        children = self._call_with_retry(
            "删除前重新列举父目录",
            lambda: self._chain.list_files(parent_native, recursion=False),
            none_is_unknown=True,
        )
        if children is None:
            raise GuardError(f"删除前无法确认父目录内容：{parent_path}")
        current = [
            self._convert(child)
            for child in children
            if str(getattr(child, "fileid", "") or "") == str(item.fileid)
        ]
        current = [child for child in current if child is not None]
        if not current:
            # 该 fileid 已不在父目录中；即使同名路径现在指向另一个 fileid，也不对替代文件操作。
            return None
        if len(current) != 1:
            raise GuardError(f"远端 fileid 出现多个条目，拒绝删除：{item.path}")
        refreshed = current[0]
        if refreshed.type.casefold() not in {"file", "fileitem"} or refreshed.path != item.path:
            raise GuardError(f"远端文件类型或路径已变化，拒绝删除：{item.path}")
        if item.size is not None and refreshed.size != item.size:
            raise GuardError(f"远端文件大小已变化，拒绝删除：{item.path}")
        if item.modify_time_ns is not None and refreshed.modify_time_ns != item.modify_time_ns:
            raise GuardError(f"远端文件修改时间已变化，拒绝删除：{item.path}")
        if item.modify_time is not None and refreshed.modify_time != item.modify_time:
            raise GuardError(f"远端文件修改时间已变化，拒绝删除：{item.path}")
        if refreshed.native is None:
            raise GuardError(f"无法取得远端文件原始条目，拒绝删除：{item.path}")
        result = self._call_with_retry(
            "删除远端重复文件",
            lambda: self._chain.delete_file(refreshed.native),
        )
        if result is True:
            return True
        # 删除返回 False/None 时仅在重新列举确认原 fileid 已消失后按幂等完成处理。
        remaining = self._call_with_retry(
            "删除后核验远端目录",
            lambda: self._chain.list_files(parent_native, recursion=False),
            none_is_unknown=True,
        )
        if remaining is None:
            raise GuardError(f"删除结果未知，且无法重新核验远端目录：{parent_path}")
        if any(str(getattr(child, "fileid", "") or "") == str(item.fileid) for child in remaining):
            raise GuardError(f"StorageChain 未确认删除成功：{item.path}")
        return None


class StrmLinkGuard(_PluginBase):
    """本地 STRM 与 MoviePilot 115 媒体库的一致性守卫。"""

    plugin_name = "STRM 同步助手"
    plugin_desc = "安全扫描本地 STRM 与 MoviePilot 存储中的媒体文件，确认远端缺失后按规则清理。"
    plugin_icon = "https://raw.githubusercontent.com/jxxghp/MoviePilot-Frontend/refs/heads/v2/src/assets/images/misc/u115.png"
    plugin_version = "0.5.6"
    plugin_author = "OpenAI"
    author_url = "https://github.com/jxxghp/MoviePilot"
    plugin_config_prefix = "strmlinkguard_"
    plugin_order = 98
    auth_level = 1
    # MoviePilot 多存储实例兼容合同要求显式声明。
    supports_storage_instances = True

    @staticmethod
    def get_render_mode() -> tuple[str, Optional[str]]:
        """使用 Vue 联邦界面，以调用 MoviePilot 文件选择器。"""
        return "vue", "dist/assets"

    def __init__(self) -> None:
        super().__init__()
        self._enabled = False
        self._config: dict[str, Any] = dict(DEFAULT_CONFIG)
        self._state_lock = threading.RLock()
        self._running = False
        self._stop_event = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._run_id: Optional[str] = None
        self._job_state: dict[str, Any] = self._initial_job_state("尚未运行")
        self._manual_remote_groups: dict[str, RemoteDuplicateGroup] = {}

    @staticmethod
    def _initial_job_state(message: str) -> dict[str, Any]:
        return {
            "status": "idle",
            "message": message,
            "progress": {"phase": "idle", "done": 0, "total": 0},
            "started_at": None,
            "finished_at": None,
            "scan": {},
            "apply": {},
        }

    @staticmethod
    def _as_bool(value: Any, default: bool = False) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        if isinstance(value, str):
            return value.strip().casefold() in {"1", "true", "yes", "on", "y", "是", "开启"}
        return default

    def init_plugin(self, config: Optional[dict] = None) -> None:
        # 宿主重载配置前先请求旧任务停止；未退出则不应用新配置。
        if self.stop_service() is False:
            raise RuntimeError("StrmLinkGuard 旧任务尚未退出，请稍后重试")
        incoming = dict(DEFAULT_CONFIG)
        if config is None:
            try:
                saved = self.get_config()
            except Exception:
                saved = None
            if isinstance(saved, dict):
                incoming.update(saved)
        elif isinstance(config, dict):
            incoming.update(config)
        legacy_dry_run = incoming.pop("dry_run", None)  # 0.5.3：移除旧的演练模式配置
        legacy_quarantine_enabled = self._as_bool(incoming.pop("quarantine_enabled", False), False)
        incoming.pop("quarantine_dir", None)
        if legacy_quarantine_enabled:
            # 旧隔离模式升级后会变成直接物理删除；必须要求用户重新确认权限。
            incoming["allow_delete"] = False
            logger.warning("StrmLinkGuard 旧版隔离目录功能已移除，为避免升级后改为直接物理删除，真实清理权限已关闭；请检查预览后重新开启")
        elif self._as_bool(legacy_dry_run, False):
            # 旧版演练开启时，即使 allow_delete 曾经打开，也不允许升级后静默开始删除。
            incoming["allow_delete"] = False
            logger.warning("StrmLinkGuard 升级后已关闭旧配置中的真实清理权限；请检查预览并在设置中重新明确开启")
        self._config = incoming
        self._enabled = self._as_bool(incoming.get("enabled", False))
        self._stop_event = threading.Event()
        with self._state_lock:
            self._running = False
            self._run_id = None
            self._job_state = self._initial_job_state("等待手动或定时扫描")
            self._manual_remote_groups = {}

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def _field(value: Any, name: str, default: Any = "") -> Any:
        if isinstance(value, dict):
            return value.get(name, default)
        return getattr(value, name, default)

    @classmethod
    def _storage_options(cls) -> list[dict[str, str]]:
        options: list[dict[str, str]] = []
        try:
            storages = StorageHelper().get_storagies() or []
            for storage in storages:
                storage_id = str(cls._field(storage, "id", "") or "")
                storage_type = str(cls._field(storage, "type", "") or "")
                name = str(cls._field(storage, "name", "") or storage_id)
                # 只展示 115，避免误选其它存储实例。
                if "115" not in f"{storage_id} {storage_type} {name}".casefold():
                    continue
                if storage_id:
                    options.append({"title": f"{name} [{storage_type}] — {storage_id}", "value": storage_id})
        except Exception as exc:
            logger.warning(f"StrmLinkGuard 获取 MoviePilot 存储实例失败：{exc}")
        return options

    def _legacy_get_form(self) -> tuple[list[dict], dict[str, Any]]:
        return [
            {
                "component": "VForm",
                "content": [
                    {"component": "VSwitch", "props": {"model": "enabled", "label": "启用插件"}},
                    {
                        "component": "VSelect",
                        "props": {
                            "model": "storage_id",
                            "label": "MoviePilot 115 存储实例",
                            "items": self._storage_options(),
                            "hint": "选择已在 MoviePilot 中配置并授权的 115 实例；本插件不读取、不保存授权信息。",
                            "persistentHint": True,
                        },
                    },
                    {
                        "component": "VTextarea",
                        "props": {
                            "model": "mappings_json",
                            "label": "本地 ↔ 115 目录映射（JSON 数组）",
                            "rows": 6,
                            "hint": '默认：[{"name":"主媒体库","local":"/strm","remote":"/媒体库"}]。按相对目录和规范化文件名配对。',
                            "persistentHint": True,
                        },
                    },
                    {"component": "VTextarea", "props": {"model": "media_extensions", "label": "远端媒体扩展名（逗号分隔）", "rows": 2}},
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "sidecar_suffixes",
                            "label": "配套 mediainfo 文件后缀（逗号分隔）",
                            "hint": "默认 -mediainfo.json,.mediainfo.json；例如 Movie.strm 对应 Movie-mediainfo.json/Movie.mediainfo.json。",
                            "persistentHint": True,
                        },
                    },
                    {"component": "VTextarea", "props": {"model": "exclude_rules", "label": "排除规则（每行一个 glob，相对于本地映射根目录）", "rows": 3}},
                    {"component": "VSwitch", "props": {"model": "allow_delete", "label": "允许执行真实删除"}},
                    {"component": "VSwitch", "props": {"model": "cleanup_empty_dirs", "label": "删除文件后清理因此变空的目录"}},
                    {"component": "VSwitch", "props": {"model": "remote_dedupe_enabled", "label": "自动按修改时间去重远端媒体（默认关闭）"}},
                    {"component": "VSwitch", "props": {"model": "remote_allow_delete", "label": "允许删除远端重复文件（需同时开启真实删除）"}},
                    {"component": "VSwitch", "props": {"model": "schedule_enabled", "label": "启用定时任务"}},
                    {"component": "VTextField", "props": {"model": "schedule_cron", "label": "定时规则（5 段 cron，默认每天 03:00）", "hint": "例如 0 3 * * *。任务会按“允许真实清理”开关执行。", "persistentHint": True}},
                    {"component": "VSwitch", "props": {"model": "notify", "label": "任务完成后发送 MoviePilot 通知"}},
                    {"component": "VTextarea", "props": {"model": "notification_template", "label": "通知模板（Jinja2）", "rows": 12, "hint": "支持 {{ 变量 }} 与 {% if 条件 %}...{% endif %}；留空使用默认模板。", "persistentHint": True}},
                ],
            }
        ], dict(DEFAULT_CONFIG)

    def _legacy_get_page(self) -> Optional[list[dict]]:
        with self._state_lock:
            state = json.loads(json.dumps(self._job_state, ensure_ascii=False, default=str))
        return [
            {"component": "VAlert", "props": {"type": "info", "variant": "tonal", "text": f"当前状态：{state.get('status')}；{state.get('message')}。"}},
            {"component": "VAlert", "props": {"type": "info", "variant": "tonal", "text": "手动入口（宿主插件 API 前缀下）：POST /preview（扫描预览）、POST /clean（重新扫描并按配置执行）、POST /remote-delete（删除手动勾选的远端文件）、GET /status（进度）、POST /stop（停止）。"}},
            {"component": "VAlert", "props": {"type": "warning", "variant": "tonal", "text": "安全策略：远端鉴权失败、超时、限流、遍历不完整、路径不安全或匹配歧义时全部保留，不作删除判断。"}},
        ]

    def get_form(self) -> tuple[Optional[list[dict]], dict[str, Any]]:
        """Vue 模式不返回 Vuetify 表单，仅提供组件初始配置。"""
        return None, dict(DEFAULT_CONFIG)

    def get_page(self) -> Optional[list[dict]]:
        """Vue 模式的详情内容由配套 Page 联邦组件呈现。"""
        return None

    def get_api(self) -> list[dict[str, Any]]:
        return [
            {"path": "/status", "endpoint": self.api_status, "methods": ["GET"], "auth": "bear", "summary": "查询扫描进度和结果"},
            {"path": "/preview", "endpoint": self.api_preview, "methods": ["POST"], "auth": "bear", "summary": "启动只扫描预览"},
            {"path": "/clean", "endpoint": self.api_clean, "methods": ["POST"], "auth": "bear", "summary": "重新扫描后按显式安全配置清理"},
            {"path": "/remote-delete", "endpoint": self.api_remote_delete, "methods": ["POST"], "auth": "bear", "summary": "按用户选择删除同名远端重复文件"},
            {"path": "/test-notification", "endpoint": self.api_test_notification, "methods": ["POST"], "auth": "bear", "summary": "发送测试通知"},
            {"path": "/stop", "endpoint": self.api_stop, "methods": ["POST"], "auth": "bear", "summary": "请求停止当前任务"},
        ]

    def get_service(self) -> Optional[list[dict[str, Any]]]:
        if not self._enabled or not self._as_bool(self._config.get("schedule_enabled", True), True):
            return []
        try:
            trigger = CronTrigger.from_crontab(str(self._config.get("schedule_cron") or "0 3 * * *"))
        except Exception as exc:
            logger.error(f"StrmLinkGuard cron 配置无效，未注册定时任务：{exc}")
            return []
        return [{"id": "StrmLinkGuard_scheduled_scan", "name": "StrmLinkGuard 定时扫描", "trigger": trigger, "func": self._scheduled_run, "kwargs": {}}]

    def _scheduled_run(self) -> None:
        self._start_job("clean", "scheduled")

    def api_status(self) -> dict[str, Any]:
        with self._state_lock:
            return json.loads(json.dumps(self._job_state, ensure_ascii=False, default=str))

    def api_preview(self) -> dict[str, Any]:
        return self._start_job("preview", "manual")

    def api_clean(self) -> dict[str, Any]:
        return self._start_job("clean", "manual")

    def api_test_notification(self) -> dict[str, Any]:
        """使用当前已保存模板发送一条零计数测试通知。"""
        try:
            text = format_notification(
                "manual",
                {},
                {
                    "dry_run": False,
                    "deleted_strm": 0,
                    "deleted_files": 0,
                    "deleted_dirs": 0,
                    "remote_deleted_files": 0,
                    "remote_already_missing": 0,
                    "remote_skipped": 0,
                },
                str(self._config.get("notification_template") or ""),
            )
            if not text:
                return {"success": False, "message": "通知模板渲染结果为空，请先填写模板"}
            self.post_message(mtype=MessageType.Plugin, title="StrmLinkGuard 测试通知", text=text)
            return {"success": True, "message": "测试通知已发送"}
        except Exception as exc:
            logger.warning(f"StrmLinkGuard 发送测试通知失败：{exc}")
            return {"success": False, "message": f"发送测试通知失败：{exc}"}

    def api_remote_delete(self, group_id: str, fileids_json: str, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            return {"accepted": False, "message": "缺少明确确认，未删除任何文件"}
        if not self._enabled:
            return {"accepted": False, "message": "插件尚未启用"}
        if not self._as_bool(self._config.get("allow_delete", False)):
            return {"accepted": False, "message": "请先在设置中开启“允许执行真实删除”"}
        if not self._as_bool(self._config.get("remote_allow_delete", False)):
            return {"accepted": False, "message": "请先在设置中开启“允许删除远端重复文件”"}
        try:
            selected_fileids = json.loads(fileids_json)
        except Exception:
            return {"accepted": False, "message": "删除列表格式无效，请重新扫描后重试"}
        if not isinstance(selected_fileids, list) or not all(isinstance(item, (str, int)) for item in selected_fileids):
            return {"accepted": False, "message": "删除列表格式无效，请重新扫描后重试"}
        selected_fileids = [str(item).strip() for item in selected_fileids if str(item).strip()]
        if not selected_fileids:
            return {"accepted": False, "message": "请至少勾选一个要删除的文件"}
        with self._state_lock:
            if self._running:
                return {"accepted": False, "message": "当前已有扫描/清理任务运行，请等待结束后再操作"}
            group = self._manual_remote_groups.get(str(group_id or ""))
            if group is None:
                return {"accepted": False, "message": "重复组已失效，请重新扫描后再选择"}
            candidate_ids = [str(item.fileid or "").strip() for item in group.candidates]
            if len(set(selected_fileids)) != len(selected_fileids) or not set(selected_fileids).issubset(set(candidate_ids)):
                return {"accepted": False, "message": "所选文件与扫描结果不一致，请重新扫描后再选择"}
            if len(selected_fileids) >= len(candidate_ids):
                return {"accepted": False, "message": "至少要保留一个远端文件"}
            previous = self._job_state
            self._running = True
            self._stop_event = threading.Event()
            run_id = uuid.uuid4().hex
            event = self._stop_event
            self._run_id = run_id
            self._job_state = dict(previous)
            self._job_state.update({
                "status": "queued", "message": "已接受手动远端重复文件删除任务",
                "mode": "manual_remote_delete", "source": "manual",
                "progress": {"phase": "queued", "done": 0, "total": len(selected_fileids)},
                "started_at": datetime.now().astimezone().isoformat(), "finished_at": None, "apply": {},
            })
            worker = threading.Thread(
                target=self._run_manual_remote_delete, args=(run_id, event, group, selected_fileids),
                name="StrmLinkGuardManualRemoteDelete", daemon=True,
            )
            self._worker = worker
            worker.start()
        return {"accepted": True, "run_id": run_id, "message": "已启动所选远端文件删除任务；通过 /status 查看结果"}

    def _run_manual_remote_delete(
        self, run_id: str, stop_event: threading.Event, group: RemoteDuplicateGroup, selected_fileids: list[str]
    ) -> None:
        started = time.monotonic()
        try:
            self._set_progress(run_id, "remote_delete", 0, len(selected_fileids))
            remote = _MoviePilotRemoteStorage(stop_event=stop_event)
            result = apply_manual_remote_delete(
                group, selected_fileids, remote,
                allow_delete=(self._as_bool(self._config.get("allow_delete", False)) and self._as_bool(self._config.get("remote_allow_delete", False))),
                stop_event=stop_event,
                progress=lambda done, total: self._set_progress(run_id, "remote_delete", done, total),
            )
            apply_dict = result.as_dict()
            apply_dict.update({
                "remote_deleted_files": result.deleted_files,
                "remote_already_missing": result.already_missing,
                "remote_skipped": result.skipped,
                "remote_candidate_files": len(selected_fileids),
                "remote_dry_run": result.dry_run,
            })
            with self._state_lock:
                if self._run_id == run_id:
                    self._job_state.update({
                        "status": "stopped" if stop_event.is_set() else "completed",
                        "message": "手动远端重复文件处理完成",
                        "progress": {"phase": "remote_delete", "done": len(selected_fileids), "total": len(selected_fileids)},
                        "finished_at": datetime.now().astimezone().isoformat(), "apply": apply_dict,
                    })
            logger.info(
                "StrmLinkGuard 手动远端重复处理 group=%s selected=%d deleted=%d already_missing=%d skipped=%d elapsed=%.2fs",
                group.group_id, len(selected_fileids), result.deleted_files, result.already_missing, result.skipped, time.monotonic() - started,
            )
            for detail in result.details:
                logger.info("StrmLinkGuard 手动远端文件处理 status=%s path=%s reason=%s", detail.get("status"), detail.get("path"), detail.get("reason"))
        except ScanCancelled as exc:
            with self._state_lock:
                if self._run_id == run_id:
                    self._job_state.update({"status": "stopped", "message": str(exc), "finished_at": datetime.now().astimezone().isoformat()})
        except Exception as exc:
            logger.error("StrmLinkGuard 手动远端删除失败：%s", exc, exc_info=True)
            with self._state_lock:
                if self._run_id == run_id:
                    self._job_state.update({"status": "failed", "message": str(exc), "finished_at": datetime.now().astimezone().isoformat()})
        finally:
            with self._state_lock:
                if self._run_id == run_id:
                    self._running = False

    def api_stop(self) -> dict[str, Any]:
        with self._state_lock:
            if not self._running:
                return {"accepted": False, "message": "当前没有运行中的任务"}
            self._stop_event.set()
            self._job_state["status"] = "stopping"
            self._job_state["message"] = "已请求停止；当前存储请求返回后停止，未完成映射不会产生清理动作"
            return {"accepted": True, "message": self._job_state["message"]}

    def _start_job(self, mode: str, source: str) -> dict[str, Any]:
        if not self._enabled:
            return {"accepted": False, "message": "插件尚未启用"}
        with self._state_lock:
            if self._running:
                return {"accepted": False, "message": "已有扫描/清理任务运行中；请先查看 status"}
            self._running = True
            self._stop_event = threading.Event()
            run_id = uuid.uuid4().hex
            event = self._stop_event
            self._run_id = run_id
            self._job_state = {
                "status": "queued",
                "message": f"已接受 {source} {mode} 任务",
                "mode": mode,
                "source": source,
                "progress": {"phase": "queued", "done": 0, "total": 0},
                "started_at": datetime.now().astimezone().isoformat(),
                "finished_at": None,
                "scan": {},
                "apply": {},
            }
            self._manual_remote_groups = {}
            worker = threading.Thread(target=self._run_job, args=(run_id, event, mode, source), name="StrmLinkGuard", daemon=True)
            self._worker = worker
            worker.start()
        return {"accepted": True, "run_id": run_id, "message": "后台任务已启动；通过 /status 查看进度"}

    def _set_progress(self, run_id: str, phase: str, done: int, total: int) -> None:
        with self._state_lock:
            if self._run_id != run_id:
                return
            self._job_state["status"] = "running"
            self._job_state["progress"] = {"phase": phase, "done": done, "total": total}

    @staticmethod
    def _parse_mappings(raw: Any) -> list[dict[str, str]]:
        if isinstance(raw, list):
            mappings = raw
        else:
            try:
                mappings = json.loads(str(raw or "[]"))
            except Exception as exc:
                raise GuardError(f"映射 JSON 无法解析：{exc}") from exc
        if not isinstance(mappings, list):
            raise GuardError("映射配置必须是 JSON 数组")
        result: list[dict[str, str]] = []
        for index, item in enumerate(mappings):
            if not isinstance(item, dict):
                raise GuardError(f"第 {index + 1} 组映射不是对象")
            result.append({"name": str(item.get("name") or f"映射 {index + 1}"), "local": str(item.get("local") or ""), "remote": str(item.get("remote") or "")})
        return result

    @staticmethod
    def _split_csv(raw: Any) -> list[str]:
        return [part.strip() for part in str(raw or "").replace("\n", ",").split(",") if part.strip()]

    def _run_job(self, run_id: str, stop_event: threading.Event, mode: str, source: str) -> None:
        started = time.monotonic()
        scan_dict: dict[str, Any] = {}
        apply_dict: dict[str, Any] = {}
        try:
            storage_id = str(self._config.get("storage_id") or "").strip()
            if not storage_id:
                raise GuardError("尚未选择 MoviePilot 115 存储实例")
            mappings = self._parse_mappings(self._config.get("mappings_json"))
            extensions = self._split_csv(self._config.get("media_extensions"))
            sidecar_suffixes = self._split_csv(self._config.get("sidecar_suffixes"))
            excludes = [line.strip() for line in str(self._config.get("exclude_rules") or "").splitlines() if line.strip()]
            remote_storage = _MoviePilotRemoteStorage(stop_event=stop_event)
            scanner = GuardScanner(
                remote_storage,
                media_extensions=extensions,
                sidecar_suffixes=sidecar_suffixes,
                exclude_patterns=excludes,
                remote_dedupe_enabled=self._as_bool(self._config.get("remote_dedupe_enabled", False)),
                stop_event=stop_event,
                progress=lambda phase, done, total: self._set_progress(run_id, phase, done, total),
            )
            report = scanner.scan(mappings, storage_id)
            with self._state_lock:
                if self._run_id == run_id:
                    self._manual_remote_groups = {group.group_id: group for group in report.manual_remote_groups}
            scan_dict = report.as_dict()
            self._log_scan(report, source)
            if stop_event.is_set():
                raise ScanCancelled("任务已停止；未开始清理")

            effective_dry_run = mode == "preview"
            allow_delete = self._as_bool(self._config.get("allow_delete", False))
            apply_report = apply_groups(
                report.groups,
                dry_run=effective_dry_run,
                allow_delete=allow_delete,
                cleanup_empty_dirs=self._as_bool(self._config.get("cleanup_empty_dirs", True), True),
                stop_event=stop_event,
            )
            remote_apply = apply_remote_duplicates(
                report.remote_groups,
                remote_storage,
                dry_run=effective_dry_run,
                allow_delete=allow_delete and self._as_bool(self._config.get("remote_allow_delete", False)),
                stop_event=stop_event,
            )
            apply_report.remote_deleted_files = remote_apply.deleted_files
            apply_report.remote_already_missing = remote_apply.already_missing
            apply_report.remote_skipped = remote_apply.skipped
            apply_report.remote_dry_run = remote_apply.dry_run
            apply_report.remote_candidate_files = len(report.remote_groups)
            apply_report.details.extend(remote_apply.details)
            apply_dict = apply_report.as_dict()
            apply_dict["remote"] = remote_apply.as_dict()
            self._log_apply(apply_report)
            self._notify_if_enabled(source, scan_dict, apply_dict)
            with self._state_lock:
                if self._run_id == run_id:
                    self._job_state.update({
                        "status": "completed" if not stop_event.is_set() else "stopped",
                        "message": "任务完成" if not stop_event.is_set() else "任务已停止",
                        "scan": scan_dict,
                        "apply": apply_dict,
                        "elapsed_seconds": round(time.monotonic() - started, 3),
                        "finished_at": datetime.now().astimezone().isoformat(),
                    })
        except ScanCancelled as exc:
            logger.warning(f"StrmLinkGuard 任务停止：{exc}")
            with self._state_lock:
                if self._run_id == run_id:
                    self._job_state.update({"status": "stopped", "message": str(exc), "scan": scan_dict, "apply": apply_dict, "finished_at": datetime.now().astimezone().isoformat()})
        except Exception as exc:
            logger.error(f"StrmLinkGuard {source} {mode} 任务失败：{exc}", exc_info=True)
            with self._state_lock:
                if self._run_id == run_id:
                    self._job_state.update({"status": "failed", "message": str(exc), "scan": scan_dict, "apply": apply_dict, "finished_at": datetime.now().astimezone().isoformat()})
        finally:
            with self._state_lock:
                if self._run_id == run_id:
                    self._running = False
                    self._worker = None

    def _notify_if_enabled(self, source: str, scan: dict[str, Any], apply: dict[str, Any]) -> None:
        if not self._as_bool(self._config.get("notify", False)):
            return
        try:
            text = format_notification(
                source,
                scan,
                apply,
                str(self._config.get("notification_template") or ""),
            )
            self.post_message(mtype=MessageType.Plugin, title="StrmLinkGuard 扫描结果", text=text)
        except Exception as exc:
            logger.warning(f"StrmLinkGuard 发送通知失败：{exc}")

    @staticmethod
    def _log_scan(report: Any, source: str) -> None:
        logger.info(
            "StrmLinkGuard 扫描汇总 source=%s scanned=%d valid=%d missing=%d skipped=%d excluded=%d unknown_mappings=%d remote_duplicate_groups=%d remote_duplicate_candidates=%d",
            source, report.scanned, report.valid, report.missing, report.skipped, report.excluded, report.unknown_mappings,
            report.remote_duplicate_groups, report.remote_duplicate_candidates,
        )
        for detail in report.details:
            if detail.get("status") in {"missing", "skipped", "unknown", "excluded", "remote_duplicate"}:
                logger.info("StrmLinkGuard %s path=%s reason=%s", detail.get("status"), detail.get("path") or detail.get("mapping"), detail.get("reason"))

    @staticmethod
    def _log_apply(report: ApplyReport) -> None:
        logger.info(
            "StrmLinkGuard 清理汇总 dry_run=%s deleted_strm=%d deleted_files=%d deleted_dirs=%d already_missing=%d skipped=%d remote_dry_run=%s remote_deleted=%d remote_already_missing=%d remote_skipped=%d",
            report.dry_run, report.deleted_strm, report.deleted_files, report.deleted_dirs, report.already_missing, report.skipped,
            report.remote_dry_run, report.remote_deleted_files, report.remote_already_missing, report.remote_skipped,
        )
        for detail in report.details:
            logger.info("StrmLinkGuard 文件操作 status=%s path=%s reason=%s", detail.get("status"), detail.get("path"), detail.get("reason"))

    def stop_service(self) -> bool:
        event = getattr(self, "_stop_event", None)
        worker = getattr(self, "_worker", None)
        if event is not None:
            event.set()
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=1.0)
            if worker.is_alive():
                logger.warning("StrmLinkGuard 后台任务尚未退出")
                return False
        with self._state_lock:
            self._enabled = False
            self._running = False
            self._worker = None
        return True

    def close(self) -> None:
        self.stop_service()
