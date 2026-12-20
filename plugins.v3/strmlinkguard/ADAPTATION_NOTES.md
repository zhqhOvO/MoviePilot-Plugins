# MoviePilot v3 适配核验说明

## 版本与核验边界

- `package.v3.json` 中插件最低宿主版本声明为 `>=3.2.12`。这只是插件清单中的最低版本，不代表对其后每个 MoviePilot 版本都完成了运行时验证。
- MoviePilot 后端当前发布线已核对为 v3.3.7（2026-12-18 发布）；插件基类、StorageChain 严格查询及目录列举入口另对照该 tag 源码复核。
- MoviePilot-Frontend 当前发布线已核对为 v3.3.6（2026-12-16 发布）；Vue 插件 SDK v1 目录选择合同对照该 tag 的 `docs/plugin-frontend-sdk.md` 和 `public/plugin-sdk/v1/index.d.ts` 核对。
- 前端 SDK 不随插件代码一同安装。旧版前端若没有 SDK v1，页面保留手动路径输入，但原生目录选择器不可用。
- 没有在实际 MoviePilot 进程或真实 115 存储实例中完成端到端验证。遇到小版本差异时，应先对照该版本源码调整宿主适配层，不得放宽清理安全策略。

## 已核对的 MoviePilot 后端合同

### 插件生命周期、界面与 API

源码位置：

- `app/sdk/plugin/base.py`
- `app/sdk/plugin/__init__.py`

本插件继承 `app.sdk.plugin._PluginBase`，并沿用以下宿主合同：

- `init_plugin(config)` 接收并应用插件配置；`get_state()` 返回插件状态。
- 基类 `get_form()` 合同返回 `(页面配置, 默认数据)`，`get_page()` 合同返回传统 Vuetify 页面配置。本插件通过 `get_render_mode()` 选择 Vue 联邦模式；当前 `get_form()` 只提供默认配置数据，实际配置与详情页由 Vue 组件渲染。
- `get_api()` 返回 `path / endpoint / methods / auth / summary` 描述，由 MoviePilot 统一注册路由，插件不自行创建 APIRouter。
- MoviePilot v3 动态路由适配器将插件端点交给 FastAPI `add_api_route`；因此 /remote-delete 的标量参数按 FastAPI 查询参数读取，前端通过 URLSearchParams 传组 ID、JSON 文件 ID 列表及显式确认。
- `get_service()` 返回 `id / name / trigger / func / kwargs`；定时任务使用宿主调度器。插件停用或重载时由 `stop_service()` 请求后台任务停止。
- 多实例存储插件声明 `supports_storage_instances = True`。

### 115 存储访问

源码位置：

- `app/chain/storage.py`
- `app/schemas/file.py`
- `app/modules/filemanager/storages/u115.py`
- `docs/storage-instances.md`

插件后端不读取 Cookie，也不直接调用 115 私有 HTTP 接口。扫描经 MoviePilot 的 `StorageChain` 进入已配置的存储实例：

```python
chain = StorageChain()
root = chain.get_file_item_strict(storage=storage_id, path=Path(remote_path))
children = chain.list_files(root, recursion=False)
```

已核对的接口签名：

- `StorageChain.get_file_item_strict(storage: str, path: Path) -> Optional[FileItem]`
- `StorageChain.list_files(fileitem: FileItem, recursion: bool = False) -> Optional[list[FileItem]]`
- `FileItem` 位于 `app.schemas.file`，包含 `storage / path / type / name / fileid` 等字段。
- 插件逐目录调用 `StorageChain.list_files(..., recursion=False)`，自行维护待遍历目录队列；分页和请求策略由 MoviePilot 的 115 存储实现负责。
- `get_file_item_strict` 只把宿主明确确认的空回执视为不存在；鉴权、网络和回执异常保持为异常。本插件最终无法完整列举时按未知处理，不据此删除。
- 115 请求和分页细节留在 MoviePilot 存储实现内；插件对严格查询/目录列举再做最多 2 次、可被停止事件中断的退避重试。任何异常、未知回执、无法解析的条目或路径结构不一致均按未知处理，不作删除判断。
- `StorageHelper.get_storagies()` 保留历史拼写并返回 `id/type/name`；旧 Vuetify 表单实现仍保留在源码中，但当前 Vue 模式不调用它。Vue 配置页通过前端 SDK 的 `catalogs.storages({ instances: true })` 读取全部存储实例。

## MoviePilot 前端 SDK v1 目录选择

配置页通过宿主传入的 `hostSdk` prop 或 `moviepilot:sdk` 注入键获取 SDK，并做能力检测。目录选择调用：

```js
hostSdk.catalogs.storages({ instances: true })
hostSdk.files.select({
  instances: true,
  storage,
  initial,
  kind: 'directory',
  multiple: false,
})
```

- `storage` 使用 MoviePilot 返回的稳定实例 ID；选择本地目录时传 `local`，选择 115 目录时传对应 115 实例 ID，不从显示名称拼接 ID。
- 选择结果必须是成功的 `PluginOperationResult`，且所选条目的 `storage`、目录 `type`、`path` 均有效并与请求一致；校验失败不会写入配置。
- 取消结果按 SDK 合同处理（包括 `success: false`、`code: 'CANCELLED'`、`cancelled: true`）；取消不会改动原映射。账号切换后会清空每组旧远端路径，要求重新选择，避免跨账号误用。
- 后端清理仍由 `StorageChain` 完成；前端文件选择器仅用于配置目录，不会替代后端存储访问或安全校验。

## 文件职责

- `plugins.v3/strmlinkguard/__init__.py`：插件生命周期、Vue 渲染模式、配置/API/定时任务、后台线程和 `StorageChain` 适配。
- `plugins.v3/strmlinkguard/core.py`：与 MoviePilot 无关的扫描、规范化配对、fail-closed、路径校验和清理核心。
- `plugins.v3/strmlinkguard/ui/src/components/Config.vue`：多组目录映射配置及 MoviePilot 原生目录选择。
- `plugins.v3/strmlinkguard/ui/src/components/Page.vue`：扫描/清理入口、实时状态和操作明细。
- `plugins.v3/strmlinkguard/dist/assets/remoteEntry.js`：MoviePilot 加载的 Vue 联邦入口及构建资源。

## 验证范围

已完成：

- Python 核心与通知格式测试通过（包括空目录清理、远端重复文件手动选择及通知格式）。
- 前端映射/SDK 参数、中文进度阶段与清理配置测试 7 项通过。
- Vue 联邦生产构建通过，产物包含 `dist/assets/remoteEntry.js`。
- 已对照宿主接口合同检查插件适配代码；以上构建和 mock 测试不等于真实账号端到端验收。

未完成：

- 未在真实 MoviePilot 进程中加载插件，也未使用真实 115 存储授权和媒体目录执行扫描/删除。
- 未进行 MoviePilot 内嵌页面浏览器端到端与视觉验收；若前端 SDK 注入行为不同，需按实际小版本合同适配。

扫描预览始终不会删除。确认预览和目录映射正确后，才在设置中显式开启真实清理权限；旧版演练模式或隔离目录为开启时，升级会先关闭真实清理权限，避免静默启用删除。