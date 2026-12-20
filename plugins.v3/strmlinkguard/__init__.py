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

from .core import ApplyReport, GuardError, GuardScanner, RemoteItem, ScanCancelled, apply_groups


DEFAULT_MAPPINGS = [{"name": "主媒体库", "local": "/strm", "remote": "/媒体库"}]
DEFAULT_EXTENSIONS = ".mkv,.mp4,.avi,.m4v,.mov,.wmv,.mpg,.mpeg,.ts,.m2ts,.webm,.flv,.iso"
DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "storage_id": "",
    "mappings_json": json.dumps(DEFAULT_MAPPINGS, ensure_ascii=False, indent=2),
    "dry_run": True,
    "allow_delete": False,
    "media_extensions": DEFAULT_EXTENSIONS,
    "sidecar_suffixes": "-mediainfo.json,.mediainfo.json",
    "exclude_rules": "",
    "schedule_enabled": True,
    "schedule_cron": "0 3 * * *",
    "quarantine_enabled": False,
    "quarantine_dir": "",
    "cleanup_empty_dirs": True,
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
        return RemoteItem(
            storage=str(getattr(item, "storage", "") or ""),
            path=path,
            type=item_type,
            name=str(getattr(item, "name", "") or Path(path).name),
            fileid=str(getattr(item, "fileid", "") or "") or None,
            native=item,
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


class StrmLinkGuard(_PluginBase):
    """本地 STRM 与 MoviePilot 115 媒体库的一致性守卫。"""

    plugin_name = "StrmLinkGuard"
    plugin_desc = "安全扫描本地 STRM 与 MoviePilot 存储中的媒体文件，确认远端缺失后按规则清理。"
    plugin_icon = "https://raw.githubusercontent.com/jxxghp/MoviePilot-Frontend/refs/heads/v2/src/assets/images/misc/u115.png"
    plugin_version = "0.4.0"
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
        self._config = incoming
        self._enabled = self._as_bool(incoming.get("enabled", False))
        self._stop_event = threading.Event()
        with self._state_lock:
            self._running = False
            self._run_id = None
            self._job_state = self._initial_job_state("等待手动或定时扫描")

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
                    {"component": "VSwitch", "props": {"model": "dry_run", "label": "演练模式（默认开启，不删除）"}},
                    {"component": "VSwitch", "props": {"model": "allow_delete", "label": "允许真实删除（还需关闭演练模式）"}},
                    {"component": "VSwitch", "props": {"model": "quarantine_enabled", "label": "使用隔离目录替代物理删除"}},
                    {"component": "VSwitch", "props": {"model": "cleanup_empty_dirs", "label": "删除文件后清理因此变空的目录"}},
                    {"component": "VTextField", "props": {"model": "quarantine_dir", "label": "隔离目录（隔离模式必填）", "placeholder": "/strm-quarantine"}},
                    {"component": "VSwitch", "props": {"model": "schedule_enabled", "label": "启用定时任务"}},
                    {"component": "VTextField", "props": {"model": "schedule_cron", "label": "定时规则（5 段 cron，默认每天 03:00）", "hint": "例如 0 3 * * *。演练模式下定时任务不会删除。", "persistentHint": True}},
                    {"component": "VSwitch", "props": {"model": "notify", "label": "任务完成后发送 MoviePilot 通知"}},
                ],
            }
        ], dict(DEFAULT_CONFIG)

    def _legacy_get_page(self) -> Optional[list[dict]]:
        with self._state_lock:
            state = json.loads(json.dumps(self._job_state, ensure_ascii=False, default=str))
        return [
            {"component": "VAlert", "props": {"type": "info", "variant": "tonal", "text": f"当前状态：{state.get('status')}；{state.get('message')}。"}},
            {"component": "VAlert", "props": {"type": "info", "variant": "tonal", "text": "手动入口（宿主插件 API 前缀下）：POST /preview（扫描预览）、POST /clean（按配置执行）、GET /status（进度）、POST /stop（停止）。"}},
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
            {"path": "/clean", "endpoint": self.api_clean, "methods": ["POST"], "auth": "bear", "summary": "启动扫描并按显式安全配置清理"},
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
            scanner = GuardScanner(
                _MoviePilotRemoteStorage(stop_event=stop_event),
                media_extensions=extensions,
                sidecar_suffixes=sidecar_suffixes,
                exclude_patterns=excludes,
                stop_event=stop_event,
                progress=lambda phase, done, total: self._set_progress(run_id, phase, done, total),
            )
            report = scanner.scan(mappings, storage_id)
            scan_dict = report.as_dict()
            self._log_scan(report, source)
            if stop_event.is_set():
                raise ScanCancelled("任务已停止；未开始清理")

            apply_report = apply_groups(
                report.groups,
                dry_run=mode == "preview" or self._as_bool(self._config.get("dry_run", True), True),
                allow_delete=self._as_bool(self._config.get("allow_delete", False)),
                quarantine_enabled=self._as_bool(self._config.get("quarantine_enabled", False)),
                quarantine_root=str(self._config.get("quarantine_dir") or "").strip() or None,
                cleanup_empty_dirs=self._as_bool(self._config.get("cleanup_empty_dirs", True), True),
                stop_event=stop_event,
            )
            apply_dict = apply_report.as_dict()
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
            text = (
                f"来源：{source}\n扫描 {scan.get('scanned', 0)} 个 STRM；有效 {scan.get('valid', 0)}；"
                f"确认缺失 {scan.get('missing', 0)}；跳过/未知 {scan.get('skipped', 0) + scan.get('unknown_mappings', 0)}。\n"
                f"删除 STRM {apply.get('deleted_strm', 0)}；处理文件 {apply.get('deleted_files', 0) + apply.get('quarantined_files', 0)}；"
                f"清理空目录 {apply.get('deleted_dirs', 0)}；演练={apply.get('dry_run', True)}。"
            )
            self.post_message(mtype=MessageType.Plugin, title="StrmLinkGuard 扫描结果", text=text)
        except Exception as exc:
            logger.warning(f"StrmLinkGuard 发送通知失败：{exc}")

    @staticmethod
    def _log_scan(report: Any, source: str) -> None:
        logger.info(
            "StrmLinkGuard 扫描汇总 source=%s scanned=%d valid=%d missing=%d skipped=%d excluded=%d unknown_mappings=%d",
            source, report.scanned, report.valid, report.missing, report.skipped, report.excluded, report.unknown_mappings,
        )
        for detail in report.details:
            if detail.get("status") in {"missing", "skipped", "unknown", "excluded"}:
                logger.info("StrmLinkGuard %s path=%s reason=%s", detail.get("status"), detail.get("path") or detail.get("mapping"), detail.get("reason"))

    @staticmethod
    def _log_apply(report: ApplyReport) -> None:
        logger.info(
            "StrmLinkGuard 清理汇总 dry_run=%s deleted_strm=%d deleted_files=%d deleted_dirs=%d quarantined=%d already_missing=%d skipped=%d",
            report.dry_run, report.deleted_strm, report.deleted_files, report.deleted_dirs, report.quarantined_files, report.already_missing, report.skipped,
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
