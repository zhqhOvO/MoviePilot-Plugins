# STRM 同步助手

## v0.6.0：全面重写前端界面

重写 Vue 联邦前端界面与组件结构：
- 新增模块化子组件（`MappingEditor`、`RemoteDuplicatesPanel`、`RecordsPanel`、`ConfirmModal`）与 API 组合式封装（`usePluginApi`）。
- 配置页增加安全等级状态栏、章节快捷跳转、本地目录重叠实时告警、Cron 可视化描述与常用预设、以及 Jinja2 通知模板变量快捷插入。
- 任务页使用应用内确认弹窗替代浏览器原生 `confirm`，支持记录按状态分类/阶段/关键字检索、耗时格式化，以及远端重复文件一键勾选旧版本（保留最新）。

## v0.5.7：调整清理按钮名称

清理按钮名称改为“扫描并清理”。

## v0.5.6：更名为 STRM 同步助手

插件显示名称更名为“STRM 同步助手”，内部插件标识保持不变。

## v0.5.5：增加测试通知

配置页新增“发送测试通知”按钮，使用已保存的通知模板发送零计数测试消息，不执行扫描或删除。

## v0.5.4：移除隔离目录功能

移除“使用隔离目录”开关及移动到隔离目录的处理逻辑。本地失效文件仅在开启“允许执行真实删除”后直接删除；扫描预览仍不删除。若升级前启用了隔离目录，升级时会自动关闭真实清理权限，需检查预览后再手动开启。

## v0.5.3：手动选择远端重复文件

扫描结果新增同名远端文件分组，可逐个勾选要删除的 fileid；后台只删除勾选项，并在删除前重新列举 MoviePilot 存储目录、复核路径/大小/修改时间/身份，且强制至少保留一个同名文件。默认的自动按修改时间去重行为仍由原开关控制。

移除“演练模式”配置项。扫描预览仍始终不删除；执行清理会重新扫描，只有“允许执行真实删除”开启时才操作本地文件。远端自动或手动删除还要求另行开启“允许删除远端重复文件”。升级时如果旧配置的演练模式为开启，插件会自动关闭本地真实清理权限，避免更新后静默开始删除；检查后可在设置中重新开启。

执行清理按钮明确标注“重新扫描并清理”，因为它不会复用较早的预览快照。

## v0.5.2：详情页快速进入设置

任务详情页标题栏新增“设置”按钮，点击后通过 MoviePilot Page 组件的 `switch` 事件打开插件原生配置页。

## v0.5.1：处理修改时间相同的远端重复媒体

修改时间相同的远端同名候选不再因无法判断新旧而全部跳过：自动去重时按 fileid 稳定选择一个保留，其余列入旧文件候选。不同扩展名仍视为不同媒体并保留；修改时间或身份缺失时自动处理仍 fail-closed。

任务通知改为可配置的沙箱 Jinja2 模板，默认只展示真实清理的处理结果；数字带千位分隔符，扫描预览不会显示拟处理项目。配置页提供“发送测试通知”按钮，使用已保存模板发送零计数测试消息。模板语法错误或渲染结果为空时回退到内置模板。插件标题现为“STRM 同步助手”。

## v0.4.0：安全清理本次产生的空目录

删除失效 STRM 及配套 mediainfo 文件后，可按配置逐级删除因此变空的子目录。默认开启该选项，但它受“允许执行真实删除”总开关控制：扫描预览不会删文件或目录。只有本次确实成功删除的文件所在目录才会进入候选；上级目录仅在本次移除了其子目录并使其变空后继续检查。映射根目录绝不会删除，仍含其他集、NFO、海报、隐藏文件或子目录的文件夹会保留，之前就空着且与本次无关的文件夹也不会被清理。详情页会统计实际清理的空文件夹并记录保留原因。

任务进度阶段（包括等待任务启动和扫描远端媒体库）已改为中文显示。

## v0.3.0：MoviePilot 原生目录选择

配置页会从 MoviePilot 插件 SDK 读取 115 存储实例，并分别打开本地目录与指定 115 实例的目录选择器，不再要求手工编辑映射 JSON。每组映射保留名称、本地路径和远端路径；原有 mappings_json 会自动加载到新界面。

目录选择调用 hostSdk.catalogs.storages({instances: true}) 与 hostSdk.files.select({instances: true, storage, initial, kind: "directory", multiple: false})。本地选择指定 storage=local；115 选择使用宿主返回的精确存储实例 ID。选择结果还会核对 storage、type 和 path；取消选择或身份不匹配时不改映射。

目录选择合同按 MoviePilot-Frontend v3.3.6 的插件 SDK v1 源码核验。联邦入口为插件目录 dist/assets/remoteEntry.js。旧前端缺少插件 SDK 时，路径字段仍可手工填写，但不能使用原生目录弹窗。

StrmLinkGuard 用于核对本地 STRM 媒体目录与 MoviePilot 已配置的 115 存储实例。当远端映射目录已被完整列举，并且本地 STRM 的对应媒体文件在远端明确不存在时，插件才会把该 STRM 列入候选。扫描预览始终不删除；实际清理需显式开启权限。

## 交付内容

```text
MoviePilot-Plugins/
├─ package.v3.json
├─ plugins.v3/strmlinkguard/
│  ├─ __init__.py                 # MoviePilot 插件适配层
│  ├─ core.py                     # 扫描、配对、fail-closed 与安全清理核心
│  ├─ notifications.py            # Jinja2 通知模板与安全回退
│  ├─ dist/assets/remoteEntry.js  # MoviePilot 加载的 Vue 联邦入口
│  └─ ui/                         # Vue 配置页、任务页及其构建源码
│     ├─ package.json
│     ├─ pnpm-lock.yaml
│     └─ src/components/Config.vue、Page.vue
├─ tests/
│  ├─ conftest.py
│  ├─ requirements.txt
│  └─ v3/strmlinkguard/
│     ├─ test_core.py
│     └─ test_notification.py
├─ ADAPTATION_NOTES.md
└─ README.md
```

## 安装

配置页和任务详情使用 Vue 联邦组件。源码位于 plugins.v3/strmlinkguard/ui，MoviePilot 加载的构建产物位于 plugins.v3/strmlinkguard/dist/assets。目录选择使用 MoviePilot 插件 SDK v1 的 files.select 和 catalogs.storages；后端仍通过 StorageChain 访问网盘。

1. 保持 `plugins.v3/strmlinkguard` 的目录结构，把它复制到 MoviePilot 使用的插件目录/插件仓库的 `plugins.v3` 下；`package.v3.json` 放在该插件包根目录。
2. 在 MoviePilot 中重新扫描、安装或重载插件。
3. 先在 MoviePilot 的存储设置中按当前版本要求完成 115 存储授权，并确认该实例能正常浏览目录。
4. 启用 StrmLinkGuard，选择对应的 115 存储实例。插件不会读取或保存 Cookie/授权令牌，而是通过 `StorageChain` 调用宿主存储能力。

## 默认配置

- 本地目录：`/strm`
- 115 媒体库目录：`/媒体库`
- 定时任务：每天 `03:00`，服务器本地时区
- 扫描预览：始终不删除
- 允许执行真实删除：关闭（需手动开启）
- 允许删除远端重复文件：关闭
- 删除后清理因此变空的子目录：开启（受真实清理开关控制，不会清理映射根目录或历史空目录）
- 配套文件：同目录、同 STRM 逻辑文件名的 `-mediainfo.json` 或 `.mediainfo.json`
- 远端媒体扩展名：`.mkv,.mp4,.avi,.m4v,.mov,.wmv,.mpg,.mpeg,.ts,.m2ts,.webm,.flv,.iso`

### 映射示例

```json
[
  {"name": "主媒体库", "local": "/strm", "remote": "/媒体库"}
]
```

多组映射：

```json
[
  {"name": "电影", "local": "/strm/movies", "remote": "/媒体库/电影"},
  {"name": "剧集", "local": "/strm/tv", "remote": "/媒体库/剧集"}
]
```

## 配对规则

- `Movie.strm` 可以对应远端 `Movie.mkv`、`Movie.mp4` 等；如果同一相对目录出现多个扩展名候选，则判为歧义并保留。
- `Movie.mkv.strm` 优先按完整逻辑名 `Movie.mkv` 对应远端同名文件；不会把 `Movie.mp4` 当成同一个文件。
- 比较时统一 Unicode NFC、大小写和路径分隔符；目录必须在组内按相对路径对应。
- STRM 文件内容中的 URL 不参与存在性判断。
- 只处理失效 `.strm` 和明确配置的同目录 mediainfo 文件，不会删除 `.nfo`、海报、字幕或整个剧集目录。
- 可选的空目录清理只使用原子 `rmdir`，不会递归删除；目录内仍有任何内容就保留。剧集中仅缺一集时，保留仍有其他集的季目录。
- 部分剧集缺失时按单集处理，不会因一集缺失删除整季。

## 手动入口

插件 API 由 MoviePilot 宿主统一挂载，使用登录令牌调用：

- `POST /preview`：扫描并生成拟处理清单，不删除（实际 URL 前缀由 MoviePilot 宿主统一挂载）
- `POST /clean`：重新扫描并按配置执行；只有 `allow_delete=true` 才会实际处理本地文件
- `GET /status`：查看实时进度、汇总、远端重复组和每个跳过/处理原因
- `POST /remote-delete?group_id=...&fileids_json=%5B...%5D&confirm=true`：按上一次扫描结果启动后台手动删除；参数经 URL 编码，所选 fileid 必须属于该组，且至少保留一个文件
- `POST /test-notification`：使用当前已保存的通知模板发送一条测试消息，不执行扫描或删除
- `POST /stop`：请求停止当前任务

同一插件实例同一时间只允许一个扫描/清理任务。

## 推荐启用顺序

1. 先调用 `preview`，核对 `status` 中的 `missing`、`skipped`、`unknown` 和候选路径。
2. 如发现远端同名文件，在详情页逐个选择要删除的候选；至少保留一个文件。
3. 确认目录映射和预览无误后，按需开启“允许执行真实删除”；远端重复项还需开启“允许删除远端重复文件”。
4. 定时任务默认每天 03:00；开启本地真实清理权限后，定时任务也会执行实际处理。

## 安全边界

- 远端严格查询失败、Cookie/授权失败、超时、限流、目录遍历异常、返回条目类型异常、目录结果为未知、路径越界或匹配歧义：均按未知处理并保留本地文件。
- 本地映射根目录和目标文件不能是符号链接；禁止经过符号链接操作；目标必须解析在允许根目录内。
- 执行前核对文件设备号、inode、大小和纳秒修改时间；扫描后被替换的文件不删除。
- 映射根目录相互重叠时拒绝整个扫描，避免重复或扩大删除范围。
- 插件停用时会请求后台任务停止；正在等待的宿主存储请求返回后才会结束，未完成映射不会进入清理。

## 测试

前端目录映射、精确存储身份、单目录选择参数、取消与结果校验测试，以及联邦构建，在 ui 目录执行 pnpm test 和 pnpm build；构建应生成 dist/assets/remoteEntry.js。源码依赖用 pnpm install --frozen-lockfile 安装。

核心测试文件覆盖：远端存在不删、远端缺失删除 STRM 与 mediainfo、远端异常 fail-closed、路径越界、跨平台大小写/Unicode、多映射、扫描预览不删除、重复执行幂等、部分剧集缺失按集处理，以及远端手动选择只删所选 fileid、至少保留一个和复核异常 fail-closed。

在有 pytest 的 MoviePilot/开发环境中运行：

```text
python -m pytest -q tests/v3/strmlinkguard
```

当前源码测试结果：Python 36 passed；前端 7 项目录选择/进度文案/配置默认值测试通过，Vue 联邦生产构建通过。测试使用 mock，不代表在真实 MoviePilot 进程或真实 115 账号中完成了端到端验证。


## 远端重复媒体（可选）

扫描发现同一相对目录、同一完整文件名在 MoviePilot 远端返回多个条目时，详情页会展示该组的路径、大小、修改时间和 fileid，可勾选具体要删除的文件；不同组独立选择，且每组至少保留一个。自动去重开启时，插件只使用 MoviePilot `FileItem.modify_time` / `modify_time_ns` 公共字段比较修改时间，保留唯一最新的候选，其余较旧候选进入清理清单。不同扩展名（例如 `.mkv` 与 `.mp4`）可能是不同片源，不会按重复项删除。

手动或自动远端删除需要同时开启“允许执行真实删除”和“允许删除远端重复文件”；手动操作只删除用户选中的 fileid。修改时间缺失、`fileid` 缺失、删除前身份变化、StorageChain 未确认成功或请求异常时，所有对应远端候选均保留。修改时间相同时按 fileid 稳定选择一个保留，其余仍须通过真实删除开关和删除前身份复核。

## 通知模板

通知可在配置页使用 Jinja2 模板，支持 `{{ variable }}` 和 `{% if condition %}...{% endif %}`。可用变量包括 `source_label`、`mode_label`、`scanned`、`valid`、`missing`、`skipped_total`、`candidate_files`、`deleted_strm`、`deleted_files`、`deleted_dirs`、`remote_duplicate_candidates`、`remote_deleted_files`；也可使用 `scan` 和 `apply` 字典。`count` 过滤器可添加千位分隔符，例如 `{{ scanned|count }}`。

你提供的 `site_name`、`artist`、`torrent_title` 等字段属于站点/种子通知上下文，StrmLinkGuard 的清理任务没有这些数据，不能直接用来填充扫描通知。模板只引用这些字段时会回退到内置清理报告，避免发出空通知。若要改 MoviePilot 全局的站点/种子通知模板，需要在 MoviePilot 对应通知配置中修改，不属于此插件的通知范围。
