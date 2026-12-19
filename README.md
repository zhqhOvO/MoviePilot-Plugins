# MoviePilot V3 插件：智能体辅助识别

`AgentRecognizeHelper` 是一个 **AI 辅助识别** 插件：在媒体整理/识别阶段，MoviePilot 原生识别无法确定文件属于哪部影视时，插件把原始文件名交给 **MoviePilot 内置智能助手所配置的 LLM**，要求模型返回结构化的片名、年份、季号、集号和置信度；校验通过后写回 `NameRecognize` 链式事件，由宿主继续匹配元数据。

- 插件 ID：`AgentRecognizeHelper`
- 插件名称：智能体辅助识别
- 插件版本：`1.1.1`
- 运行环境：MoviePilot v3（包索引声明 `>=3.0.0`）
- UI 模式：Vuetify JSON，无需前端构建
- 额外依赖：无。直接复用 MoviePilot 已安装的 `LLMHelper`、LangChain 消息组件与系统模型配置
- 模型凭证：插件**不保存、不要求填写 API Key**；Provider、模型 ID、API Key、Base URL、代理、思考模式等全部沿用 MoviePilot 内置智能助手设置
- 外部行为：模型调用只向已配置的内置模型发起一次文本补全请求；开启通知后仅通过 MoviePilot 的 `post_message` 使用你已配置的通知渠道。不调用其他网站，不执行模型给出的指令，不直接改名、移动、删除或改写任何文件

> 这里的“直接调用内置智能体”是指：在整理回调中通过宿主的 `LLMHelper.get_llm(streaming=False)` 使用 **MoviePilot 系统智能助手背后的同一个模型配置**，完成一次结构化的文件名识别。它不会启动带工具的完整聊天 Agent 会话，也不会让模型调用 MoviePilot 工具；这样识别结果可校验、耗时相对可控，也不会在整理线程里产生额外副作用。

> **只在原生识别失败后执行**：MoviePilot 通过 `RECOGNIZE_PLUGIN_FIRST`（界面描述为“优先使用辅助识别”）决定调用顺序，默认是 `false`，即先原生识别、失败后才调用插件。若该选项被开启，MoviePilot 会先调用所有识别增强插件，插件拿到的只是文件名，无法判断原生是否本可成功。为避免抢跑，v1.1.1 起插件检测到 `RECOGNIZE_PLUGIN_FIRST=true` 时会**主动跳过 AI 调用、不回填事件**，并在日志和详情页提示；请在 MoviePilot 系统设置中关闭“优先使用辅助识别”，关闭后插件才会在原生失败的兜底阶段运行。

## 目录结构

```text
moviepilot-plugins-local/
├── package.v3.json
├── README.md
├── plugins.v3/
│   └── agentrecognizehelper/
│       ├── __init__.py          # V3 插件入口：配置、事件处理、缓存、历史、Token 统计、通知、详情页
│       └── recognizer.py        # 内置 LLM 调用、提示词、JSON 提取、字段校验与 Token 用量提取
└── tests/
    └── v3/
        └── agentrecognizehelper/
            ├── test_recognizer.py # 响应解析、归一化、异步调用、超时、连接回收与 Token 提取
            └── test_plugin.py     # 生命周期、回填、置信度、缓存、历史、Token 统计、通知与页面
```

## 使用前提

1. MoviePilot v3 正常运行，镜像为 `jxxghp/moviepilot-v3:latest` 或兼容版本。
2. 已在 MoviePilot 系统设置中配置内置智能助手使用的模型，并在内置助手里确认模型可以正常回复。插件读取的是同一套运行时配置，不需要也不应该在插件中重复填写密钥。
3. 了解 AI 调用会消耗模型额度，且模型可能给出错误片名。插件提供最低置信度过滤、单次超时、缓存、命中记录、Token 统计和通知来帮助观察，但最终仍建议核对整理日志与详情页。
4. 如需接收识别通知，先在 MoviePilot 中配置好可用的通知渠道和收件人路由；插件沿用宿主通知开关，不单独保存渠道凭证。

插件不会主动检测或修改系统模型设置。启用时若未检测到 `LLM_PROVIDER` / `LLM_MODEL`，日志和详情页会给出警告；真正调用失败时只记录警告并放弃回填，不会中断 MoviePilot 的原生整理流程。

## 工作原理

1. MoviePilot 在识别影视时发出 `ChainEventType.NameRecognize` 链式事件，事件载荷只有待识别的原始标题（通常是文件名）。默认只有原生识别失败时才进入插件辅助识别；若系统开启“识别插件优先”，插件也会先被尝试。
2. 若事件数据已有 `name` 或 `source_plugin`，插件立即退出，不覆盖其他识别插件的成果，也不重复消耗模型额度。
3. 插件先查内存缓存。未命中时调用内置 `LLMHelper.get_llm(streaming=False)`，由宿主解析当前系统智能助手模型配置并创建模型客户端。
   在进入此步骤前，插件会检查 `RECOGNIZE_PLUGIN_FIRST`；若为开启状态则立即返回，不查缓存、不调用模型、不写统计、不发通知，让 MoviePilot 先执行原生识别。
4. 插件发送一条 System 消息（结构化识别提示词）和一条 Human 消息（清理后的文件名），等待模型回复。
5. 从回复中提取 JSON，校验并归一化字段，同时从模型响应元数据中提取输入、输出和总 Token，得到 `AIRecognitionResult(name, year, season, episode, confidence, usage)`。
6. 若 `confidence` 低于配置阈值，或调用超时/失败/返回格式不合法，则不写回事件，不缓存失败结果；MoviePilot 可继续原生回退逻辑。真实模型调用消耗的 Token（若上游已上报）仍会计入累计统计，并可按配置发送失败通知。
7. 校验通过后写入：

   | 事件字段 | 含义 |
   | --- | --- |
   | `name` | 模型识别出的标准片名 |
   | `year` | 四位年份字符串或 `None` |
   | `season` | 季号整数或 `None`，保留第 0 季 |
   | `episode` | 集号整数或 `None` |
   | `source_plugin` | 固定为 `AgentRecognizeHelper` |

8. MoviePilot 用修正后的要素重新查询元数据。**插件只提供识别要素，不提供元数据源**；若标准片名在 TMDB 等数据源中仍查不到，整理仍可能失败。

真实 AI 调用成功回填后，插件累计 Token/调用统计、写入识别历史，并按配置通过 MoviePilot 通知渠道发送成功通知；缓存命中只复用结果并记录为“缓存”，不重复累计 Token 或发送通知。

MoviePilot 还会比较修正后的 `name`、`year` 与它原先解析出的片名、年份：两者都相同时不会重新匹配媒体（即使季集不同）。因此 AI 主要适合把原生解析出的噪音名称纠正为不同的、可检索的官方标题，或补正年份；若片名和年份本来已解析正确，仅靠修改季集通常不会触发重查。

## 模型返回协议

默认提示词要求模型只返回如下 JSON：

```json
{"name":"狂飙","year":"2023","season":1,"episode":8,"confidence":0.93}
```

字段处理规则：

| 字段 | 处理 |
| --- | --- |
| `name` | 必填字符串；兼容 `title` 别名键和大小写不同的键名。去掉首尾空白、控制字符并折叠空白；空值、`Unknown`、`未知`、`null` 等无效名称会拒绝整条结果；最长 200 字符 |
| `year` | 可为整数、浮点整数或字符串；提取其中合理的四位年份（1800–2199）。`"2023年"`、`2023`、`2023.0` 都可归一为 `"2023"`；无法识别时降级为 `None`，不因此丢弃有效片名 |
| `season` | 接受非负整数或只含一个数字的字符串，例如 `1`、`"1"`、`"S01"`、`"第2季"`；范围 0–99；负数、小数或无法解析时为 `None` |
| `episode` | 接受非负整数或只含一个数字的字符串，例如 `8`、`"08"`、`"E08"`；范围 0–9999；负数、小数或无法解析时为 `None` |
| `confidence` | 模型自报的 0–1 置信度。支持 `0.93`、`"93%"`、`93`（按百分比兼容）；缺失或无效时按 `1.0` 处理；结果限制在 0–1 |

模型回复的容错：

- 支持纯 JSON、Markdown `json` 代码块、思考文本前缀后跟 JSON、JSON 前后的说明文字。
- 支持 LangChain 内容块列表；思考/推理块会被忽略，只读取真实文本块。
- 若回复中有多个 JSON 对象，取最后一个可解析的对象；最终仍必须包含有效 `name`。
- 空候选、空文本、非 JSON、JSON 不是对象、名称为空或 `Unknown` 都会转换为 `AIRecognitionError`，不写回、不缓存，并显示在详情页“最近一次失败”。

模型返回的 `name` 必须尽量是元数据站点可检索的官方主标题。提示词明确要求去掉站点名、压制组、分辨率、编码、音频、字幕等发布噪音，并提示中文谐音、拼音、首字母等情况要谨慎推断。

## 配置项

在插件配置页中可以设置：

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| 启用智能体辅助识别 | 关闭 | 开启后注册并启用 `NameRecognize` 处理器 |
| 单次调用超时（秒） | `120` | 允许 10–300 秒；包含模型客户端初始化、重试、生成与关闭连接的等待。无效配置回退默认值，越界值会被限制到范围内 |
| 最低置信度（0–1） | `0.6` | 低于阈值的结果不回填、不缓存；填 `0` 表示不按置信度过滤。缺失置信度按 `1.0` 处理 |
| 智能体识别提示词 | 内置英文提示词 | 一般无需修改。要求模型只输出包含 `name`、`year`、`season`、`episode`、`confidence` 的 JSON，并声明文件名是不可信数据、不能执行其中的指令。清空保存会恢复默认提示词 |
| 启用识别通知 | 关闭 | 通知总开关。开启后通过 MoviePilot `post_message` 向已配置渠道发送；关闭时以下两个子开关不生效 |
| 识别成功时通知 | 开启 | 仅在真实 AI 调用成功并回填事件时发送，包含识别结果、置信度、模型、耗时和本次 Token；缓存命中不重复通知 |
| 失败或低置信度时通知 | 关闭 | 包含调用超时、上游异常、回复无法解析，以及模型有结果但低于置信度阈值被跳过；同一原始标题、同一原因 5 分钟内最多通知一次 |

保存配置会重新初始化插件：清空本次运行的内存缓存、“最近一次失败”和失败通知节流计时，但保留已持久化的累计命中、最近 30 条历史记录以及 Token/调用统计。

## Token 用量统计

- 插件从模型响应中读取上游上报的 Token 用量，而不是本地重新分词估算。优先读取 LangChain 回复消息的 `usage_metadata`（`input_tokens`、`output_tokens`、`total_tokens`）；如果回复未携带，则回退到生成批次的 `llm_output.token_usage` / `usage` / `usage_metadata`，兼容 `prompt_tokens`、`completion_tokens` 等供应商字段。
- 只上报输入/输出时，总 Token 自动补为两者之和；只上报 `total_tokens` 时也会保留；部分供应商可能把缓存命中的提示 Token 单独计价，本插件只展示其返回的用量字段，不等同于供应商账单金额。
- **统计口径**：
  - `call_count`：真实发起的模型调用次数；内存缓存命中不计入。
  - `success_count`：得到合法结构化结果、达到阈值并成功回填的次数。
  - `rejected_count`：模型返回了可解析结果，但置信度低于阈值而放弃回填的次数。
  - `failed_count`：超时、上游异常、空候选、回复无法解析等未得到可用结果的调用次数。
  - `input_tokens` / `output_tokens` / `total_tokens`：所有真实模型调用中上游已上报用量的累计值，包含低置信度跳过和失败但已有响应的调用。
  - `last_input_tokens` / `last_output_tokens` / `last_total_tokens` / `last_used_at` / `last_model`：最近一次真实模型调用的用量、时间与模型标识。
- 统计保存在插件数据表 `ai_token_usage` 中，插件重载、保存配置、容器重启后继续累计；升级自 v1.0.x 时首次为零值。模型未上报用量时，调用次数仍会增加，但 Token 字段保持零值，通知显示“模型未返回 Token 用量”。
- 超时或连接失败可能发生在供应商计费响应之前，此时插件拿不到用量，只能记为 0；是否计费以模型供应商账单为准。

## 识别通知

- 通知通过 `_PluginBase.post_message(mtype=MessageType.Plugin, title=..., text=...)` 发出，沿用 MoviePilot 的通知渠道、收件人路由、通知开关与插件图标；插件不直接调用任何第三方通知 API。
- **成功通知**（真实 AI 调用成功回填）：标题为“智能体辅助识别 · 识别成功”，正文包含原始标题、识别结果（片名/年份/季集）、置信度、模型 `Provider / Model ID`、耗时、本次 Token（输入/输出/合计）。
- **失败通知**：标题为“智能体辅助识别 · 识别失败”，正文包含原始标题、失败原因、模型和已上报的 Token；超时、上游异常、格式错误或空候选都可触发（需开启失败通知）。
- **低置信度跳过通知**：标题为“智能体辅助识别 · 低置信度跳过”，正文包含原始标题、模型猜测的结果、实际置信度与阈值、模型和已消耗 Token；归入“失败或低置信度时通知”开关控制。
- 同一原始标题、同一失败/跳过原因在 300 秒内最多通知一次，避免整理大量同名异常文件时刷屏；Token 统计和日志仍逐次记录。不同标题或不同原因分别计算。
- 缓存命中不重复发送成功通知，也不计入调用次数与 Token。通知发送异常只写警告日志，不影响事件回填、历史或统计。

## 缓存与历史

- **成功结果内存缓存**：键为“当前 Provider + 当前模型 ID + 原始标题”，同一模型下相同文件名重复触发时直接复用，不重复请求模型。
- 缓存只保存成功且达到置信度阈值的结果；失败、超时、低置信度结果不缓存，后续仍可重试。
- 每条缓存有效期 24 小时，最多 500 条；超过上限时先清理过期项，再淘汰最早写入的缓存。缓存只在内存中，插件重载、重新保存配置或 MoviePilot 重启后清空。
- 切换系统智能助手的 Provider 或模型 ID 后，缓存键自动变化，不会把旧模型结果用于新模型。
- **识别历史**：每次成功回填（包括缓存命中）累计命中次数 +1，并在插件数据表保存最近 30 条：时间、原始标题、识别结果、置信度、本次 Token、来源（`AI · 耗时` 或 `缓存`）。缓存命中的 Token 列显示 0；模型未上报用量的真实调用或旧版本历史显示 `—`。历史保存失败只记录警告，不影响事件写回。
- **最近一次失败**：仅保存在内存中，展示失败时间和原因，不包含 API Key；下一次成功后自动清除。

## 详情页

- 显示插件是否启用，以及当前检测到的内置模型 `Provider / Model ID`；若检测到 `RECOGNIZE_PLUGIN_FIRST=true`，状态区显示“插件已暂停调用 AI”的警告而不是绿色运行中。
- 显示内存缓存中的成功结果数量、累计识别命中次数。
- 模型未配置时显示警告；最近一次调用失败时显示时间、标题与错误原因。
- **Token 用量与调用统计卡片**：总 Token（副标题为累计输入/输出）、真实模型调用次数（副标题为成功/跳过/失败次数）、最近一次 Token（副标题为最近输入/输出）、当前模型（副标题为最近调用时间）。
- 展示最近 30 条成功识别记录，便于核对 AI 是否把文件名识别正确。列依次为时间、原始标题、识别结果、置信度、Token、来源：时间 188px、置信度 88px、Token 92px 右对齐、来源 112px 均固定宽度且单行；原始标题与识别结果各占 30% 并自动换行。鼠标悬停在统计值、标题或识别结果上可查看完整文本。

## 在 MoviePilot 中通过 GitHub 订阅（推荐）

- GitHub 仓库：<https://github.com/zhqhOvO/MoviePilot-Plugins>
- 插件索引：<https://raw.githubusercontent.com/zhqhOvO/MoviePilot-Plugins/main/package.v3.json>
- 当前版本：`1.1.1`
- GitHub Release：标签 `AgentRecognizeHelper_v1.1.1`，资产 `agentrecognizehelper_v1.1.1.zip`

MoviePilot 的远程插件市场配置项为 `PLUGIN_MARKET`，多个仓库地址使用英文逗号分隔。要保留官方市场并同时订阅本仓库，可在系统设置中把下面的地址加入插件市场仓库列表，或在 Compose 环境变量中设置：

```yaml
environment:
  - PLUGIN_MARKET=https://github.com/jxxghp/MoviePilot-Plugins,https://github.com/zhqhOvO/MoviePilot-Plugins
```

重建容器后进入 MoviePilot → 插件市场 → 刷新，搜索 **智能体辅助识别**（作者 `zhqhOvO`，版本 `1.1.1`）→ 安装或更新。

`package.v3.json` 已声明 `"release": true`，MoviePilot 默认优先从 GitHub Release 下载规范的插件资产；若 Release 暂时不可用，宿主也会回退到 GitHub `plugins.v3/agentrecognizehelper/` 文件列表安装。仓库默认分支必须保持为 `main`，因为 MoviePilot 从该分支读取插件索引。

## 本地离线安装（可选）

本目录同时是一个最小 MoviePilot 本地插件仓库，所有文件为 UTF-8。压缩包解压后顶层目录名为 `moviepilot-plugins-local`，其中 `package.v3.json` 只包含 `AgentRecognizeHelper`。

### Docker / 飞牛 fnOS 本地源示例

1. 把压缩包解压到 MoviePilot Compose 项目目录下的 `local-plugins`，确保存在：

   ```text
   <Compose项目目录>/local-plugins/moviepilot-plugins-local/package.v3.json
   ```

2. Compose 中挂载并设置环境变量：

   ```yaml
   volumes:
     - ./local-plugins:/local-plugins
   environment:
     - PLUGIN_LOCAL_REPO_PATHS=/local-plugins/moviepilot-plugins-local
   ```

3. 重新创建容器（例如 `docker compose up -d --force-recreate`），确认容器内可读：

   ```sh
   docker exec <MoviePilot容器名> ls /local-plugins/moviepilot-plugins-local
   ```

   应看到 `package.v3.json` 和 `plugins.v3`。

4. 进入 MoviePilot 网页 → 插件市场 → 刷新 → 搜索 **智能体辅助识别**（作者 `zhqhOvO`，版本 `1.1.1`）→ 安装或更新。
5. 打开插件配置，开启“启用智能体辅助识别”，按需调整超时、置信度、Token 通知相关开关，保存。
6. 查看 MoviePilot 日志，启用成功时应出现类似：

   ```text
   [智能体辅助识别] 已启用：使用 MoviePilot 内置智能助手模型 deepseek / deepseek-chat，超时 120 秒，最低置信度 0.60，通知：关闭
   ```

   实际 Provider 与模型以你的系统配置为准。

如果之前在同一个本地仓库里解压过旧版规则插件，请先清理旧的 `moviepilot-plugins-local` 目录再解压新版，或在 MoviePilot 已安装插件里卸载旧的“文件名辅助识别”，避免同时启用两个识别增强插件。它们都会写 `NameRecognize` 事件，同时开启时只能有一个结果生效。

### 非 Docker

把 `moviepilot-plugins-local` 放到运行 MoviePilot 的系统用户可读的位置，在 MoviePilot 运行环境中设置同名 `PLUGIN_LOCAL_REPO_PATHS` 指向该仓库根目录，重启后在插件市场安装并启用。

## 测试与验证

在仓库根目录运行（开发环境为 Python 3.12.14）：

```powershell
python -X utf8 -m unittest discover -s tests/v3/agentrecognizehelper -p "test_*.py" -v
```

当前共 **48 项测试全部通过**，覆盖：

- 模型回复为纯 JSON、代码块、思考前缀、内容块列表、空候选、非法 JSON、`Unknown` 名称时的解析与拒绝；
- 年份、季号、集号、置信度的字符串/数值归一化、范围校验和缺失值降级；
- Token 用量从回复 `usage_metadata`、生成批次 `llm_output.token_usage`、`response_metadata.usage` 的提取与优先级；仅输入/输出、仅 total、缺失用量的兼容；失败但已消耗 Token 的错误携带用量；
- `LLMHelper.get_llm(streaming=False)` 调用参数、System/Human 消息内容、文件名控制字符清理与提示词注入防护文本；
- 异步模型调用的成功、上游异常、超时取消、连接关闭与旧版同步/无 `close_llm` 兼容；
- 同步事件回调在普通线程及已有事件循环线程中的桥接；
- 插件停用、启用、重复初始化、停止服务、已有结果不覆盖、异常隔离；
- 原生优先保护：`RECOGNIZE_PLUGIN_FIRST` 布尔/字符串解析、插件优先时零 AI 调用/零 Token/零通知/零历史写回、详情页警告、关闭开关后无需重载即恢复兜底；
- 置信度阈值过滤、成功缓存、缓存模型隔离、切换模型重新调用、缓存清空；缓存命中不重复计 Token、不发通知；
- 历史持久化、最近 30 条上限、历史保存失败隔离；Token/调用统计累计、成功/低置信度/失败分类、持久化跨重载恢复、统计保存失败隔离；
- 成功通知内容与字段、失败和低置信度通知、总开关与分项开关、五分钟同类失败节流、通知渠道异常隔离、`MessageType.Plugin` 调用；
- 配置范围限制、默认提示词恢复、通知默认值、Vuetify JSON 配置表单、详情页 Token 卡片与六列表格列宽/换行样式、V3 包元数据一致性。

**验证范围说明**：当前工作区没有运行中的 MoviePilot 实例，也没有可用的内置模型凭证，因此测试使用宿主替身和假 `LLMHelper` 验证调用链、超时与清理逻辑；同时对照 MoviePilot v3 源码确认了 `app.agent.llm.helper.LLMHelper.get_llm`（异步）、`extract_text_content`、`close_llm`、`NameRecognize` 事件、`_PluginBase` 与系统设置入口。v3.0.0 的 `LLMHelper.get_llm` 同样存在；`close_llm` 是可选调用。**尚未在你的 MoviePilot 容器里用真实模型执行端到端整理。** 首次部署后建议先选一个原生识别失败的文件观察详情页与日志；若真实模型回复不符合默认协议，详情页会显示“模型返回内容无法解析”及具体原因，可据此调整提示词。

## 已知边界与风险

- 只根据**文件名文本**识别，不读取视频画面、音轨、字幕或 NFO；无法凭画面认出文件名完全没有信息的文件。
- AI 可能幻觉或把相似片名认错。默认置信度阈值 0.6 只是模型自报值的过滤，不是事实正确性的保证；可在详情页核对命中记录，必要时提高阈值或清空提示词恢复默认。
- 每次真实调用都会消耗系统智能助手所配置模型的 Token/额度；超时或失败也会占用调用时间。缓存只减少相同模型下重复文件名的调用，不同文件名仍各自请求模型。
- Token 数是模型供应商响应中上报的用量，不是本地计费；供应商未上报、超时中断或只返回部分字段时可能显示 0 或仅部分统计，实际费用以供应商账单为准。统计只保存在本插件数据中，不回溯导入安装前的调用。
- 通知依赖 MoviePilot 已启用并配置好的通知渠道；未配置渠道或宿主通知开关关闭时，`post_message` 可能不会产生外部消息。失败/低置信度通知同一标题同一原因五分钟内节流一次，成功通知不去重但缓存命中不重复通知。
- 调用是同步发生在 `NameRecognize` 回调中的：模型响应慢会拖慢当前文件的辅助识别；默认超时 120 秒，允许调整为 10–300 秒。模型很慢或一次整理大量陌生文件时，请评估整理耗时和费用。
- 仅处理影视名称辅助识别，不处理音乐、不修改下载、刮削或重命名模板。
- 仅使用系统内置智能助手模型配置，不读取第三方 Agent Tokens 插件动态分配的供应商，也不启动完整 Agent 工具调用循环。
- 缓存不持久化；历史持久化但不包含模型原始回复全文，只保存归一化结果和摘要。
- 若原生已解析出与 AI 完全相同的片名和年份，MoviePilot 会认为无需重新识别；本插件无法绕过该判断。
- 仅当 `RECOGNIZE_PLUGIN_FIRST=false`（原生优先）时插件才会调用 AI。若该选项为 `true`，为保证不抢在原生识别前，本插件会暂停 AI 功能；这是 MoviePilot 的全局识别顺序，不能由插件在单次失败后再次获得回调，因此必须关闭该选项。
- 标准片名中如包含 `.`，MoviePilot 写回辅助识别结果时会把点替换为空格，这是宿主行为。
