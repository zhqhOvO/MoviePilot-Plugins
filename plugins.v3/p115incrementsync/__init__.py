from asyncio import to_thread
from pathlib import Path
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from p115client import P115Client
from p115client.tool.attr import normalize_attr
from p115client.tool.fs_files import fs_files_iter

from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .version import VERSION

STRM_URL_MARKER = "/api/v1/plugin/P115IncrementSync/redirect?pickcode="
PREVIOUS_STRM_URL_MARKER = "/api/v1/plugin/P115StrmHelper/redirect_url?pickcode="


class P115IncrementSync(_PluginBase):
    """独立运行的 115 网盘增量 STRM 同步插件"""

    plugin_name = "115网盘增量STRM同步"
    plugin_desc = "定期同步新增的115网盘媒体文件，并按安全阈值清理失效STRM"
    plugin_icon = (
        "https://raw.githubusercontent.com/jxxghp/MoviePilot-Frontend/"
        "refs/heads/v2/src/assets/images/misc/u115.png"
    )
    plugin_version = VERSION
    plugin_author = "DDSRem"
    author_url = "https://github.com/DDSRem"
    plugin_config_prefix = "p115incrementalsync_"
    plugin_order = 99
    auth_level = 1

    def init_plugin(self, config: Optional[Dict[str, Any]] = None) -> None:
        """读取配置并启动定时同步"""
        self.stop_service()
        self._config = config or {}
        self._lock = Lock()
        cookie = str(self._config.get("cookie") or "").strip()
        self._client = P115Client(cookie) if cookie else None

        if not self._config.get("enabled") or not self._client:
            return

        cron = str(self._config.get("cron") or "0 */2 * * *").strip()
        try:
            trigger = CronTrigger.from_crontab(cron)
        except Exception as exc:
            logger.error(f"115增量同步 Cron 配置无效: {exc}")
            return

        self._scheduler = BackgroundScheduler()
        self._scheduler.add_job(self.sync_now, trigger=trigger, id="p115_increment_sync")
        self._scheduler.start()

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """返回插件配置页面"""
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VSwitch",
                        "props": {"model": "enabled", "label": "启用定时同步"},
                    },
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "cookie",
                            "label": "115 Cookie",
                            "type": "password",
                        },
                    },
                    {
                        "component": "VTextarea",
                        "props": {
                            "model": "path_mappings",
                            "label": "目录映射（本地目录#115目录，每行一组）",
                            "rows": 4,
                            "placeholder": "/media/Movies#/电影\n/media/TV#/电视剧",
                        },
                    },
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "cron",
                            "label": "同步周期（五位 Cron）",
                            "placeholder": "0 */2 * * *",
                        },
                    },
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "media_extensions",
                            "label": "媒体扩展名（逗号分隔）",
                            "placeholder": "mkv,mp4,avi,mov",
                        },
                    },
                    {
                        "component": "VSwitch",
                        "props": {
                            "model": "remove_missing",
                            "label": "清理失效 STRM",
                        },
                    },
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "max_delete_percent",
                            "label": "单轮最大删除比例（百分比）",
                            "placeholder": "10",
                        },
                    },
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "moviepilot_address",
                            "label": "MoviePilot 外部访问地址",
                            "placeholder": "http://127.0.0.1:3000",
                        },
                    },
                ],
            }
        ], {
            "enabled": False,
            "cookie": "",
            "path_mappings": "",
            "cron": "0 */2 * * *",
            "media_extensions": "mkv,mp4,avi,mov,ts,wmv,m4v",
            "remove_missing": False,
            "max_delete_percent": 10,
            "moviepilot_address": "",
        }

    def get_page(self) -> List[Dict[str, Any]]:
        """返回插件详情页"""
        enabled = bool(getattr(self, "_config", {}).get("enabled"))
        status_text = "已启用定时同步" if enabled else "未启用定时同步"
        return [
            {
                "component": "VAlert",
                "props": {
                    "type": "info",
                    "variant": "tonal",
                    "text": f"{status_text}。可通过配置页设置目录映射和同步周期。",
                },
            },
            {
                "component": "VAlert",
                "props": {
                    "type": "warning",
                    "variant": "tonal",
                    "text": "清理失效 STRM 受单轮删除比例阈值保护，仅处理本插件或原 P115StrmHelper 生成的 STRM。",
                },
            },
        ]

    def get_api(self) -> List[Dict[str, Any]]:
        """返回同步和播放跳转接口"""
        return [
            {
                "path": "/sync_now",
                "endpoint": self.sync_now_api,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "立即执行增量同步",
            },
            {
                "path": "/redirect",
                "endpoint": self.redirect,
                "methods": ["GET"],
                "allow_anonymous": True,
                "summary": "115 STRM 播放跳转",
            },
        ]

    async def sync_now_api(self) -> JSONResponse:
        """立即运行一次同步"""
        try:
            started = await to_thread(self.sync_now)
            if not started:
                return JSONResponse(
                    {"success": False, "message": "增量同步正在运行"},
                    status_code=409,
                )
            return JSONResponse({"success": True, "message": "同步完成"})
        except Exception as exc:
            logger.error(f"115增量同步失败: {exc}", exc_info=True)
            return JSONResponse({"success": False, "message": str(exc)}, status_code=500)

    def sync_now(self) -> bool:
        """扫描配置目录并同步新增、删除的 STRM 文件"""
        if not self._client:
            raise RuntimeError("请先配置115 Cookie")
        if not self._lock.acquire(blocking=False):
            logger.info("115增量同步正在运行，跳过重复触发")
            return False
        try:
            mappings = self._parse_mappings(str(self._config.get("path_mappings") or ""))
            if not mappings:
                raise ValueError("请至少配置一组本地目录#115目录映射")

            extensions = {
                f".{item.strip().lower().lstrip('.')}"
                for item in str(self._config.get("media_extensions") or "mkv,mp4")
                .replace("，", ",")
                .split(",")
                if item.strip()
            }
            address = str(self._config.get("moviepilot_address") or "").strip().rstrip("/")
            if not address:
                raise ValueError("请配置 MoviePilot 外部访问地址")

            expected: set[Path] = set()
            created_count = 0
            for local_root, remote_root in mappings:
                local_root.mkdir(parents=True, exist_ok=True)
                remote_files = self._scan_remote(remote_root)
                for relative_path, pickcode in remote_files:
                    if Path(relative_path).suffix.lower() not in extensions:
                        continue
                    target = self._safe_local_path(
                        local_root, relative_path
                    ).with_suffix(".strm")
                    expected.add(target)
                    strm_url = f"{address}{STRM_URL_MARKER}{pickcode}"
                    if not target.exists():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(strm_url, encoding="utf-8")
                        created_count += 1
                    elif self._is_managed_strm(target):
                        if target.read_text(encoding="utf-8").strip() != strm_url:
                            target.write_text(strm_url, encoding="utf-8")

            if self._config.get("remove_missing"):
                removed_count = self._remove_missing(expected)
            else:
                removed_count = 0
            logger.info(
                f"115增量同步完成，新增 STRM {created_count} 个，清理失效 STRM {removed_count} 个"
            )
            return True
        finally:
            self._lock.release()

    async def redirect(
        self, request: Request, pickcode: str = ""
    ) -> JSONResponse | RedirectResponse:
        """获取115临时下载地址并返回302跳转"""
        if not self._client or len(pickcode) != 17 or not pickcode.isalnum():
            return JSONResponse(
                {"success": False, "message": "115 Cookie 或 pickcode 无效"},
                status_code=400,
            )
        user_agent = request.headers.get("user-agent", "")
        try:
            url = await to_thread(self._client.download_url, pickcode, user_agent=user_agent)
            return RedirectResponse(url=str(url), status_code=302)
        except Exception as exc:
            logger.error(f"115 STRM 播放地址获取失败: {exc}", exc_info=True)
            return JSONResponse({"success": False, "message": "获取115播放地址失败"}, status_code=502)

    def stop_service(self) -> None:
        """停止定时任务"""
        scheduler = getattr(self, "_scheduler", None)
        if scheduler:
            scheduler.shutdown(wait=False)
        self._scheduler = None

    @staticmethod
    def _parse_mappings(value: str) -> List[Tuple[Path, str]]:
        """解析本地目录与115目录映射"""
        result = []
        for line in value.splitlines():
            if not line.strip():
                continue
            parts = line.split("#", 1)
            if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
                raise ValueError(f"目录映射格式错误: {line}")
            local_root = Path(parts[0].strip()).expanduser().resolve()
            if local_root == Path(local_root.anchor):
                raise ValueError(f"本地同步目录不能是文件系统根目录: {local_root}")
            remote_path = parts[1].strip().strip("/")
            if not remote_path:
                raise ValueError("115同步目录不能是网盘根目录")
            remote_root = f"/{remote_path}"
            result.append((local_root, remote_root))
        return result

    def _scan_remote(self, remote_root: str) -> List[Tuple[str, str]]:
        """递归读取115目录并返回相对路径与 pickcode"""
        response = self._client.fs_dir_getid(remote_root)
        root_cid = int(response.get("id", -1))
        if root_cid <= 0:
            raise FileNotFoundError(f"115目录不存在或无法读取: {remote_root}")

        result: List[Tuple[str, str]] = []
        pending = [(root_cid, "")]
        while pending:
            cid, parent = pending.pop()
            for batch in fs_files_iter(self._client, cid):
                for raw_item in batch.get("data", []):
                    item = normalize_attr(raw_item)
                    name = str(item.get("name") or "")
                    if not name or name in {".", ".."} or "/" in name or "\\" in name:
                        continue
                    relative_path = f"{parent}/{name}" if parent else name
                    if item.get("is_dir"):
                        pending.append((int(item["id"]), relative_path))
                    elif item.get("pickcode"):
                        result.append((relative_path, str(item["pickcode"])))
        return result

    @staticmethod
    def _safe_local_path(root: Path, relative_path: str) -> Path:
        """确保映射后的文件仍位于本地根目录内"""
        target = (root / relative_path).resolve()
        target.relative_to(root)
        return target

    @staticmethod
    def _is_managed_strm(path: Path) -> bool:
        """识别本插件及原插件生成的 STRM"""
        try:
            content = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return False
        return STRM_URL_MARKER in content or PREVIOUS_STRM_URL_MARKER in content

    def _remove_missing(self, expected: set[Path]) -> int:
        """清除网盘已不存在的 STRM，并应用单轮删除比例保护"""
        local_roots = [
            root
            for root, _ in self._parse_mappings(
                str(self._config.get("path_mappings") or "")
            )
        ]
        existing = {
            path.resolve()
            for root in local_roots
            for path in root.rglob("*")
            if path.is_file()
            and path.suffix.lower() == ".strm"
            and self._is_managed_strm(path)
        }
        missing = existing - expected
        if not missing:
            return 0
        threshold = max(
            0.0,
            min(100.0, float(self._config.get("max_delete_percent") or 0)),
        )
        if existing and len(missing) * 100 / len(existing) > threshold:
            delete_percent = len(missing) * 100 / len(existing)
            logger.warning(
                f"本轮计划删除 {len(missing)} 个 STRM，占现有文件 "
                f"{delete_percent:.1f}%，超过阈值 {threshold:.1f}%，已跳过清理"
            )
            return 0
        removed_count = 0
        for path in missing:
            if path.is_file() and path.suffix.lower() == ".strm":
                path.unlink()
                removed_count += 1
        return removed_count

    def get_state(self) -> bool:
        """返回插件启用状态"""
        return bool(getattr(self, "_config", {}).get("enabled"))
