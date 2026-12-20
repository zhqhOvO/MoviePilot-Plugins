# MoviePilot v3 适配核验说明

## 核验依据

当前工作区的 `work/MoviePilot-src` 是从 `jxxghp/MoviePilot` 源码树导出的相关源码；`work/moviepilot-tree.json` 记录的源码树 SHA 为 `3ae107ecb62c71855b5f985ae4475e892c8bbaca`。源码中 `package.v3.json` 的 115 相关插件条目标注 `system_version >=3.2.12`。因此本插件按 **MoviePilot v3.2.12 及后续保持以下 SDK 合同的版本**适配；不能把它表述为对所有未来最新版的无条件验证。

## 已核对的 MoviePilot 合同

### 插件基类、生命周期和页面

源码位置：

- `app/sdk/plugin/base.py`
- `app/sdk/plugin/__init__.py`

已核对：

- 插件继承 `app.sdk.plugin._PluginBase`。
- `init_plugin(config)` 接受配置并用于生效配置。
- `get_state()` 返回插件状态。
- `get_form()` 返回 `(页面配置, 默认数据)`。
- `get_page()` 返回 Vuetify 页面配置。
- `get_api()` 返回 `path / endpoint / methods / auth / summary` 描述，由宿主统一注册；插件不自行创建 APIRouter。
- `get_service()` 返回 `id / name / trigger / func / kwargs`，`trigger` 支持 `CronTrigger.from_crontab()`。
- `stop_service()` 是插件停用/重载的停止钩子。
- `StorageHelper`、`StorageChain`、`FileItem` 是面向插件的稳定存储入口；多实例插件需要声明 `supports_storage_instances = True`。

### 115 访问

源码位置：

- `app/chain/storage.py`
- `app/schemas/file.py`
- `app/modules/filemanager/storages/u115.py`
- `docs/storage-instances.md`

本插件只使用：

```python
chain = StorageChain()
root = chain.get_file_item_strict(storage=storage_id, path=Path(remote_path))
children = chain.list_files(root, recursion=False)
```

已核对的真实签名：

- `StorageChain.get_file_item_strict(storage: str, path: Path) -> Optional[FileItem]`
- `StorageChain.list_files(fileitem: FileItem, recursion: bool = False) -> Optional[list[FileItem]]`
- `FileItem` 位于 `app.schemas.file`，包含 `storage / path / type / name / fileid` 等字段。
- 115 存储模块的直接目录函数为 `list(fileitem)`；源码按每页最多 1000 项、offset 递增分页，短页结束，列举请求失败抛出异常。插件不直接调用 115 HTTP，而是让 `StorageChain` 进入该实现。\n- 115 存储模块源码还包含每秒 3 次普通接口限速、风控冷却和有限 HTTP 错误重试；插件适配层对严格查询/目录列举再做最多 2 次、带停止事件的指数退避重试，最终仍无法确认时按未知处理。
- `get_file_item_strict` 只把宿主严格确认的空回执作为“不存在”；鉴权、网络和回执异常保持为异常。插件将这些异常转为 `unknown`，不删除。
- `StorageHelper.get_storagies()` 的历史拼写在 `docs/storage-instances.md` 中明确保留；返回对象包含 `id/type/name`，配置页用它选择具体 115 实例。

## 适配层位置

- `plugins.v3/strmlinkguard/__init__.py`：只负责 MoviePilot 插件生命周期、配置表单、API、定时任务、线程和 `StorageChain` 适配。
- `plugins.v3/strmlinkguard/core.py`：不依赖 MoviePilot 的扫描、规范化配对、fail-closed、安全路径校验和清理逻辑，方便单元测试。

如果你的部署版本在这些方法的字段或导入路径上有差异，只需要先调整 `__init__.py` 适配层；不要修改核心安全规则来绕过宿主接口不兼容。

## 验证范围

已完成：

- 两个 Python 文件和测试文件的 AST 解析。
- `core.py` 编译检查。
- 核心 smoke 验证：远端存在不删、远端缺失删除 STRM/mediainfo、部分剧集缺失按集处理。
- 测试源码覆盖用户要求的主要场景，包括远端异常、路径越界、大小写/Unicode、多映射、演练和幂等。

未完成、不能声称已通过：

- 没有在真实 MoviePilot 进程中加载插件。
- 没有在真实 115 Cookie 和真实媒体目录上运行。
- 当前交付环境没有 pytest 和完整 MoviePilot 运行依赖，因此没有给出完整 pytest 通过结论。
- 没有测试 MoviePilot 前端对 Vuetify 配置页在每个小版本的视觉表现；API 入口仍可作为手动入口。

安装后必须先用演练模式运行并检查 `status.scan.details`，确认 STRM 命名、远端扩展名和 mediainfo 文件命名符合你的实际库，再考虑开启真实删除。
