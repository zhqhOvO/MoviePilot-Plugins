<script setup>
import { computed, inject, onMounted, reactive, ref } from 'vue'
import MappingEditor from './MappingEditor.vue'
import { usePluginApi } from '../composables/usePluginApi.js'
import {
  buildDirectoryPickerRequest,
  CRON_PRESETS,
  DEFAULT_CONFIG,
  DEFAULT_MAPPINGS,
  DEFAULT_MEDIA_EXTENSIONS,
  DEFAULT_NOTIFICATION_TEMPLATE,
  DEFAULT_SIDECAR_SUFFIXES,
  describeCron,
  detectMappingIssues,
  filterStorageOptions,
  parseMappings,
  resolveDirectorySelection,
  serializeMappings,
  TEMPLATE_VARIABLES,
} from '../utils.js'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: () => ({}) },
  hostSdk: { type: Object, default: null },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close', 'switch'])

const injectedSdk = inject('moviepilot:sdk', null)
const sdk = computed(() => props.hostSdk ?? injectedSdk)
const pluginApi = usePluginApi(props)

const config = reactive({ ...DEFAULT_CONFIG, ...props.initialConfig })
const legacyDryRunEnabled = config.dry_run === true || config.dry_run === 1 || ['true', '1', 'yes', 'on'].includes(String(config.dry_run).toLowerCase())
const legacyQuarantineEnabled = config.quarantine_enabled === true || config.quarantine_enabled === 1 || ['true', '1', 'yes', 'on'].includes(String(config.quarantine_enabled).toLowerCase())
if (legacyDryRunEnabled || legacyQuarantineEnabled) config.allow_delete = false
delete config.dry_run
delete config.quarantine_enabled
delete config.quarantine_dir

const initialMappings = parseMappings(config.mappings_json)
const mappings = ref(initialMappings.mappings.map((mapping) => ({ ...mapping })))
const mappingError = ref(initialMappings.error)
const storageOptions = ref([])
const previousStorageId = ref(String(config.storage_id || ''))
const loadingStorages = ref(false)
const busyKey = ref('')
const errorMessage = ref('')
const infoMessage = ref(
  legacyQuarantineEnabled
    ? '旧版“使用隔离目录”功能已移除；为防止升级后变为直接物理删除，真实清理权限已关闭。检查预览后可在此页重新开启。'
    : legacyDryRunEnabled
      ? '已移除旧版演练模式；为防止升级后意外删除，真实清理权限已关闭。检查预览后可在此页重新开启。'
      : ''
)

const supportsFolderPicker = computed(() => Boolean(sdk.value?.supports?.('files.select') && sdk.value?.files?.select))
const selectedStorage = computed(() => storageOptions.value.find((item) => item.value === config.storage_id))
const cronInfo = computed(() => describeCron(config.schedule_cron))
const mappingIssues = computed(() => detectMappingIssues(mappings.value))

const safetyStatus = computed(() => {
  if (!config.allow_delete) {
    return { label: '安全模式（仅扫描，不删除文件）', color: 'success', icon: 'mdi-shield-check-outline' }
  }
  if (config.remote_allow_delete) {
    return { label: '已授权本地删除 + 远端重复文件删除', color: 'error', icon: 'mdi-shield-alert-outline' }
  }
  return { label: '已授权本地失效 STRM 清理', color: 'warning', icon: 'mdi-shield-outline' }
})

const sections = [
  { id: 'section-storage', label: '01 存储实例' },
  { id: 'section-mappings', label: '02 目录映射' },
  { id: 'section-rules', label: '03 扫描规则' },
  { id: 'section-safety', label: '04 清理安全' },
  { id: 'section-schedule', label: '05 定时与通知' },
]

function scrollToSection(id) {
  const el = typeof document !== 'undefined' ? document.getElementById(id) : null
  el?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

async function loadStorages() {
  if (!sdk.value?.catalogs?.storages) {
    errorMessage.value = '此 MoviePilot 前端未提供插件 SDK 目录选择能力。请更新前端，或在路径框中手动填写目录。'
    return
  }
  loadingStorages.value = true
  try {
    const result = await sdk.value.catalogs.storages({ instances: true })
    const data = result?.data ?? result
    storageOptions.value = filterStorageOptions(data)
    if (!config.storage_id && storageOptions.value.length === 1) {
      config.storage_id = storageOptions.value[0].value
    }
    previousStorageId.value = String(config.storage_id || '')
    if (config.storage_id && !storageOptions.value.some((item) => item.value === config.storage_id)) {
      infoMessage.value = '已保存的 115 存储实例当前未出现在 MoviePilot 存储列表中，请重新选择账号。'
    }
    if (!storageOptions.value.length) {
      errorMessage.value = '没有找到已配置的 115 存储实例。请先在 MoviePilot 存储设置中添加并授权 115。'
    }
  } catch (error) {
    errorMessage.value = '读取 MoviePilot 存储列表失败：' + (error?.message || String(error))
  } finally {
    loadingStorages.value = false
  }
}

function pickerInitial(storage, path) {
  const cleanPath = String(path || '').trim()
  if (!cleanPath) return undefined
  return {
    storage,
    path: cleanPath,
    type: 'dir',
    name: cleanPath.split(/[\\/]/).filter(Boolean).at(-1) || cleanPath,
  }
}

async function chooseDirectory({ index, side }) {
  errorMessage.value = ''
  infoMessage.value = ''
  const storage = side === 'local' ? 'local' : String(config.storage_id || '')
  if (!storage) {
    errorMessage.value = '请先选择已在 MoviePilot 中配置的 115 存储实例。'
    return
  }
  if (!supportsFolderPicker.value) {
    errorMessage.value = '当前 MoviePilot 前端未提供原生目录选择器；你仍可在目录路径框中手动填写。'
    return
  }

  const key = `${index}:${side}`
  busyKey.value = key
  try {
    const currentPath = mappings.value[index]?.[side]
    const requestPayload = buildDirectoryPickerRequest(storage, pickerInitial(storage, currentPath))
    const result = await sdk.value.files.select(requestPayload)
    const resolved = resolveDirectorySelection(result, storage)
    if (resolved.cancelled) return
    if (resolved.error) throw new Error(resolved.error)
    mappings.value = mappings.value.map((item, idx) => (idx === index ? { ...item, [side]: resolved.path } : item))
  } catch (error) {
    if (String(error?.code || '').toUpperCase() === 'CANCELLED' || error?.cancelled) return
    errorMessage.value = '目录选择失败：' + (error?.message || String(error))
  } finally {
    busyKey.value = ''
  }
}

function handleStorageChange(value) {
  const nextStorageId = String(value || '')
  if (previousStorageId.value && nextStorageId && previousStorageId.value !== nextStorageId) {
    mappings.value = mappings.value.map((mapping) => ({ ...mapping, remote: '' }))
    infoMessage.value = '115 存储账号已切换。为避免沿用其他账号的目录，请为每组映射重新选择 115 目录后再保存。'
  }
  previousStorageId.value = nextStorageId
}

function restoreDefaults() {
  mappings.value = DEFAULT_MAPPINGS.map((mapping) => ({ ...mapping }))
  mappingError.value = ''
  errorMessage.value = ''
  infoMessage.value = '已恢复默认映射；保存配置后才会写入生效。'
}

function appendTemplateVariable(snippet) {
  const current = String(config.notification_template || '')
  const separator = current && !current.endsWith('\n') && !current.endsWith(' ') ? ' ' : ''
  config.notification_template = current + separator + snippet
}

function fillDefaultTemplate() {
  config.notification_template = DEFAULT_NOTIFICATION_TEMPLATE
  infoMessage.value = '已填入内置默认通知模板。'
}

function saveConfig() {
  errorMessage.value = ''
  infoMessage.value = ''
  if (mappingError.value) {
    errorMessage.value = '当前已有映射配置无法读取。请先检查路径并修复映射，或点击“恢复默认映射”后再保存。'
    return
  }
  if (!String(config.storage_id || '').trim()) {
    errorMessage.value = '请选择 MoviePilot 中已配置的 115 存储实例。'
    scrollToSection('section-storage')
    return
  }
  const cleaned = mappings.value.map((mapping, index) => ({
    name: String(mapping.name || '').trim() || `映射 ${index + 1}`,
    local: String(mapping.local || '').trim(),
    remote: String(mapping.remote || '').trim(),
  }))
  const validation = detectMappingIssues(cleaned)
  if (validation.globalWarnings.length) {
    errorMessage.value = validation.globalWarnings[0]
    scrollToSection('section-mappings')
    return
  }
  if (!cleaned.length || cleaned.some((mapping) => !mapping.local || !mapping.remote)) {
    errorMessage.value = '每组映射都必须选择或填写本地目录和 115 目录。'
    scrollToSection('section-mappings')
    return
  }
  if (config.schedule_enabled && !cronInfo.value.valid) {
    errorMessage.value = '定时任务已开启，请填写有效的 5 段 Cron 表达式。'
    scrollToSection('section-schedule')
    return
  }
  const saved = { ...config, mappings_json: serializeMappings(cleaned) }
  delete saved.dry_run
  delete saved.quarantine_enabled
  delete saved.quarantine_dir
  emit('save', saved)
}

async function sendTestNotification() {
  errorMessage.value = ''
  infoMessage.value = ''
  busyKey.value = 'test-notification'
  try {
    const data = await pluginApi.sendTestNotification()
    if (data?.success === false) throw new Error(data.message || '测试通知发送失败')
    infoMessage.value = data?.message || '测试通知已发送。请先保存配置后再测试最新模板。'
  } catch (error) {
    errorMessage.value = error?.message || String(error)
  } finally {
    busyKey.value = ''
  }
}

onMounted(loadStorages)
</script>

<template>
  <div class="guard-config">
    <header class="hero-header">
      <div class="hero-copy">
        <div class="hero-eyebrow">STRM SYNC ASSISTANT · CONFIG</div>
        <h2>目录映射与清理设置</h2>
        <p>通过 MoviePilot 原生目录选择器与 StorageChain 接口安全核对本地 STRM 与 115 媒体库，插件不读取或保存 Cookie。</p>
      </div>
      <div class="hero-controls">
        <v-switch v-model="config.enabled" color="primary" label="启用插件" hide-details inset />
        <v-btn size="small" variant="tonal" color="primary" prepend-icon="mdi-view-dashboard-outline" @click="emit('switch')">
          任务面板
        </v-btn>
      </div>
    </header>

    <div class="status-strip">
      <v-chip size="small" :color="safetyStatus.color" variant="tonal" :prepend-icon="safetyStatus.icon">
        {{ safetyStatus.label }}
      </v-chip>
      <div class="section-nav">
        <button v-for="sec in sections" :key="sec.id" type="button" class="nav-pill" @click="scrollToSection(sec.id)">
          {{ sec.label }}
        </button>
      </div>
    </div>

    <v-alert v-if="errorMessage" type="error" variant="tonal" density="comfortable" closable @click:close="errorMessage = ''">
      {{ errorMessage }}
    </v-alert>
    <v-alert v-if="infoMessage" type="info" variant="tonal" density="comfortable" closable @click:close="infoMessage = ''">
      {{ infoMessage }}
    </v-alert>

    <section id="section-storage" class="section-card">
      <div class="section-heading">
        <div class="section-icon">01</div>
        <div class="section-title-group">
          <h3>115 存储实例</h3>
          <p>选择已在 MoviePilot 存储设置中完成授权的 115 实例。</p>
        </div>
        <v-spacer />
        <v-btn size="small" variant="text" prepend-icon="mdi-refresh" :loading="loadingStorages" @click="loadStorages">
          刷新实例
        </v-btn>
      </div>

      <v-select
        v-model="config.storage_id"
        :items="storageOptions"
        item-title="title"
        item-value="value"
        label="MoviePilot 115 实例"
        placeholder="请选择 115 存储实例"
        :loading="loadingStorages"
        :disabled="loadingStorages"
        variant="outlined"
        density="comfortable"
        hide-details="auto"
        @update:model-value="handleStorageChange"
      />

      <div class="storage-footer">
        <span v-if="selectedStorage" class="storage-badge">
          <span class="dot-ok" />当前选择：{{ selectedStorage.title }}
        </span>
        <span v-else class="storage-badge muted">尚未绑定 115 存储实例</span>
        <span class="sdk-badge">
          <v-icon size="14">{{ supportsFolderPicker ? 'mdi-check-circle-outline' : 'mdi-alert-circle-outline' }}</v-icon>
          {{ supportsFolderPicker ? '原生目录选择器已就绪' : '手动路径输入模式' }}
        </span>
      </div>
    </section>

    <MappingEditor
      v-model="mappings"
      :mapping-error="mappingError"
      :storage-id="String(config.storage_id || '')"
      :busy-key="busyKey"
      :supports-folder-picker="supportsFolderPicker"
      @choose-directory="chooseDirectory"
      @restore-defaults="restoreDefaults"
    />

    <section id="section-rules" class="section-card">
      <div class="section-heading">
        <div class="section-icon">03</div>
        <div class="section-title-group">
          <h3>扫描与配对规则</h3>
          <p>仅处理失效 `.strm` 与严格匹配的 mediainfo 配套文件，不触碰海报、字幕、NFO 或其它媒体。</p>
        </div>
      </div>

      <div class="rules-grid">
        <div class="rule-field">
          <v-text-field
            v-model="config.media_extensions"
            label="远端媒体扩展名（逗号分隔）"
            hint="默认包含 .mkv、.mp4、.avi 等常见视频及 .iso"
            persistent-hint
            variant="outlined"
            density="comfortable"
          />
          <button
            v-if="config.media_extensions !== DEFAULT_MEDIA_EXTENSIONS"
            type="button"
            class="inline-reset"
            @click="config.media_extensions = DEFAULT_MEDIA_EXTENSIONS"
          >
            恢复默认扩展名
          </button>
        </div>

        <div class="rule-field">
          <v-text-field
            v-model="config.sidecar_suffixes"
            label="配套 mediainfo 文件后缀（逗号分隔）"
            hint="如 Movie.strm 对应 Movie-mediainfo.json 或 Movie.mediainfo.json"
            persistent-hint
            variant="outlined"
            density="comfortable"
          />
          <button
            v-if="config.sidecar_suffixes !== DEFAULT_SIDECAR_SUFFIXES"
            type="button"
            class="inline-reset"
            @click="config.sidecar_suffixes = DEFAULT_SIDECAR_SUFFIXES"
          >
            恢复默认后缀
          </button>
        </div>

        <div class="rule-field full-row">
          <v-textarea
            v-model="config.exclude_rules"
            label="排除规则（每行一条 glob，相对于各自本地映射根目录）"
            placeholder="例如：&#10;*/预告片/*&#10;*/花絮/*"
            hint="命中规则的本地 STRM 不会进入清理候选。"
            persistent-hint
            rows="3"
            auto-grow
            variant="outlined"
            density="comfortable"
          />
        </div>
      </div>
    </section>

    <section id="section-safety" class="section-card">
      <div class="section-heading">
        <div class="section-icon">04</div>
        <div class="section-title-group">
          <h3>清理安全策略</h3>
          <p>扫描预览始终只读；只有显式开启对应删除权限后，“扫描并清理”及定时任务才会执行物理删除。</p>
        </div>
      </div>

      <div class="safety-grid">
        <div class="safety-card" :class="{ 'danger-active': config.allow_delete }">
          <div class="safety-card-head">
            <v-switch v-model="config.allow_delete" color="error" label="允许执行真实删除" hide-details inset />
            <v-chip size="x-small" :color="config.allow_delete ? 'error' : 'success'" variant="tonal">
              {{ config.allow_delete ? '高风险已开启' : '已保护' }}
            </v-chip>
          </div>
          <p>开启后，“扫描并清理”与定时任务会物理删除确认缺失的本地 STRM 及配套 mediainfo 文件；关闭时仅列出候选。</p>
        </div>

        <div class="safety-card">
          <div class="safety-card-head">
            <v-switch v-model="config.cleanup_empty_dirs" color="primary" label="删除后清理空文件夹" hide-details inset />
            <v-chip size="x-small" color="primary" variant="tonal">安全原子 rmdir</v-chip>
          </div>
          <p>仅逐级清理本次删除文件后变空的子目录；含有任何文件/子目录或映射根目录本身绝对保留。</p>
        </div>

        <div class="safety-card">
          <div class="safety-card-head">
            <v-switch v-model="config.remote_dedupe_enabled" color="primary" label="自动按修改时间去重远端媒体" hide-details inset />
            <v-chip size="x-small" variant="tonal">默认关闭</v-chip>
          </div>
          <p>仅在“扫描并清理”中自动保留最新修改时间的文件；时间缺失时全部保留，时间相同时按 fileid 稳定保留一个。</p>
        </div>

        <div class="safety-card" :class="{ 'danger-active': config.remote_allow_delete }">
          <div class="safety-card-head">
            <v-switch v-model="config.remote_allow_delete" color="error" label="允许删除远端重复文件" hide-details inset />
            <v-chip size="x-small" :color="config.remote_allow_delete ? 'error' : 'success'" variant="tonal">
              {{ config.remote_allow_delete ? '远端可删' : '已保护' }}
            </v-chip>
          </div>
          <p>控制自动去重与任务页手动勾选删除远端重复项；需同时开启“允许执行真实删除”并通过删除前二次身份校验。</p>
        </div>
      </div>

      <v-alert
        v-if="config.remote_allow_delete && !config.allow_delete"
        class="safety-tip"
        type="info"
        variant="tonal"
        density="compact"
      >
        当前仅开启了“允许删除远端重复文件”，但总开关“允许执行真实删除”仍为关闭状态，因此不会执行任何远端删除。
      </v-alert>
    </section>

    <section id="section-schedule" class="section-card">
      <div class="section-heading">
        <div class="section-icon">05</div>
        <div class="section-title-group">
          <h3>定时任务与通知模板</h3>
          <p>定时任务由 MoviePilot 调度器在后台执行，不阻塞主进程。</p>
        </div>
      </div>

      <div class="schedule-box">
        <div class="schedule-toggle">
          <v-switch v-model="config.schedule_enabled" color="primary" label="启用定时扫描任务" hide-details inset />
          <span class="cron-status" :class="{ invalid: config.schedule_enabled && !cronInfo.valid }">
            <v-icon size="14">{{ cronInfo.valid ? 'mdi-clock-outline' : 'mdi-alert-outline' }}</v-icon>
            {{ cronInfo.label }}
          </span>
        </div>
        <div class="cron-editor">
          <v-text-field
            v-model="config.schedule_cron"
            label="Cron 表达式（5 段）"
            placeholder="0 3 * * *"
            :disabled="!config.schedule_enabled"
            variant="outlined"
            density="comfortable"
            hide-details="auto"
          />
          <div class="preset-chips">
            <button
              v-for="preset in CRON_PRESETS"
              :key="preset.value"
              type="button"
              class="preset-chip"
              :class="{ active: config.schedule_cron === preset.value }"
              :disabled="!config.schedule_enabled"
              @click="config.schedule_cron = preset.value"
            >
              {{ preset.label }}
            </button>
          </div>
        </div>
      </div>

      <div class="notify-divider" />

      <div class="notify-header">
        <v-switch v-model="config.notify" color="primary" label="任务完成后发送 MoviePilot 通知" hide-details inset />
        <div class="notify-actions">
          <v-btn size="small" variant="text" prepend-icon="mdi-file-document-edit-outline" @click="fillDefaultTemplate">
            填入默认模板
          </v-btn>
          <v-btn
            size="small"
            variant="tonal"
            color="primary"
            prepend-icon="mdi-bell-ring-outline"
            :loading="busyKey === 'test-notification'"
            :disabled="Boolean(busyKey)"
            @click="sendTestNotification"
          >
            发送测试通知
          </v-btn>
        </div>
      </div>

      <v-textarea
        v-model="config.notification_template"
        class="template-textarea"
        label="通知模板（Jinja2）"
        placeholder="留空将使用内置默认统计模板；支持 {{ 变量 }} 与 {% if 条件 %}...{% endif %}"
        hint="测试通知使用当前已保存的模板发送零计数消息，请先点击下方“保存配置”后再测试最新修改。"
        persistent-hint
        rows="8"
        auto-grow
        variant="outlined"
        density="comfortable"
      />

      <div class="variables-box">
        <div class="variables-label">点击插入常用变量：</div>
        <div class="variables-chips">
          <button
            v-for="item in TEMPLATE_VARIABLES"
            :key="item.key"
            type="button"
            class="var-chip"
            :title="item.snippet"
            @click="appendTemplateVariable(item.snippet)"
          >
            <span>{{ item.label }}</span>
            <code>{{ item.key }}</code>
          </button>
        </div>
        <p class="template-note">
          此模板仅用于本插件清理结果通知（不提供 <code>site_name</code>、<code>torrent_title</code> 等站点种子字段）；若模板语法错误或渲染结果为空，将自动回退至内置模板。
        </p>
      </div>
    </section>

    <footer class="sticky-footer">
      <div class="footer-status">
        <v-icon size="16" :color="mappingIssues.hasErrors ? 'warning' : 'success'">
          {{ mappingIssues.hasErrors ? 'mdi-alert-circle-outline' : 'mdi-check-circle-outline' }}
        </v-icon>
        <span>
          {{ mappingIssues.hasErrors ? '目录映射仍有待完善项，保存前请核对。' : '配置结构已就绪，点击保存后立即生效。' }}
        </span>
      </div>
      <div class="footer-buttons">
        <v-btn variant="text" @click="emit('close')">取消</v-btn>
        <v-btn color="primary" variant="flat" prepend-icon="mdi-content-save-outline" @click="saveConfig">保存配置</v-btn>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.guard-config {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 4px 2px 14px;
  color: rgb(var(--v-theme-on-surface));
}

.hero-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  padding: 6px 4px 2px;
}

.hero-eyebrow {
  color: rgb(var(--v-theme-primary));
  font-size: 10.5px;
  font-weight: 750;
  letter-spacing: 0.14em;
}

.hero-copy h2 {
  margin: 4px 0 5px;
  font-size: 21px;
  font-weight: 700;
  letter-spacing: -0.02em;
}

.hero-copy p {
  margin: 0;
  color: rgba(var(--v-theme-on-surface), 0.66);
  font-size: 13px;
  line-height: 1.55;
}

.hero-controls {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: 0 0 auto;
}

.status-strip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  border: 1px solid rgba(var(--v-border-color), 0.62);
  border-radius: 12px;
  background: rgba(var(--v-theme-surface-variant), 0.16);
}

.section-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.nav-pill {
  padding: 4px 10px;
  border: 1px solid rgba(var(--v-border-color), 0.65);
  border-radius: 999px;
  background: rgba(var(--v-theme-surface), 0.6);
  color: rgba(var(--v-theme-on-surface), 0.78);
  font-size: 11.5px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.nav-pill:hover {
  border-color: rgb(var(--v-theme-primary));
  color: rgb(var(--v-theme-primary));
}

.section-card {
  min-width: 0;
  padding: 18px 20px;
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  border-radius: 16px;
  background: rgba(var(--v-theme-surface), 0.78);
}

.section-heading {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 14px;
}

.section-icon {
  display: grid;
  width: 34px;
  height: 34px;
  flex: 0 0 34px;
  place-items: center;
  border-radius: 10px;
  color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.12);
  font-size: 11px;
  font-weight: 750;
}

.section-title-group {
  min-width: 0;
}

.section-title-group h3 {
  margin: 0 0 2px;
  font-size: 15px;
  font-weight: 650;
}

.section-title-group p {
  margin: 0;
  color: rgba(var(--v-theme-on-surface), 0.64);
  font-size: 12.5px;
  line-height: 1.5;
}

.storage-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 12px;
  font-size: 12px;
}

.storage-badge {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: rgba(var(--v-theme-on-surface), 0.78);
  overflow-wrap: anywhere;
}

.storage-badge.muted {
  color: rgba(var(--v-theme-on-surface), 0.54);
}

.dot-ok {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: rgb(var(--v-theme-success));
}

.sdk-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: rgba(var(--v-theme-on-surface), 0.62);
}

.rules-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

.rule-field {
  min-width: 0;
}

.full-row {
  grid-column: 1 / -1;
}

.inline-reset {
  margin-top: 4px;
  padding: 0;
  border: none;
  background: transparent;
  color: rgb(var(--v-theme-primary));
  font-size: 11.5px;
  cursor: pointer;
}

.safety-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.safety-card {
  min-width: 0;
  padding: 13px 14px;
  border: 1px solid rgba(var(--v-border-color), 0.65);
  border-radius: 12px;
  background: rgba(var(--v-theme-surface-variant), 0.14);
  transition: border-color 0.18s ease, background-color 0.18s ease;
}

.safety-card.danger-active {
  border-color: rgba(var(--v-theme-error), 0.55);
  background: rgba(var(--v-theme-error), 0.05);
}

.safety-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.safety-card p {
  margin: 0;
  color: rgba(var(--v-theme-on-surface), 0.66);
  font-size: 12px;
  line-height: 1.5;
}

.safety-tip {
  margin-top: 12px;
}

.schedule-box {
  display: grid;
  grid-template-columns: minmax(220px, 1fr) minmax(260px, 1.3fr);
  gap: 16px;
  align-items: start;
}

.schedule-toggle {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.cron-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: rgba(var(--v-theme-on-surface), 0.68);
  font-size: 12px;
}

.cron-status.invalid {
  color: rgb(var(--v-theme-error));
}

.cron-editor {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.preset-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.preset-chip {
  padding: 3px 9px;
  border: 1px solid rgba(var(--v-border-color), 0.68);
  border-radius: 999px;
  background: transparent;
  color: rgba(var(--v-theme-on-surface), 0.72);
  font-size: 11.5px;
  cursor: pointer;
}

.preset-chip.active {
  border-color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.12);
  color: rgb(var(--v-theme-primary));
  font-weight: 600;
}

.preset-chip:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.notify-divider {
  height: 1px;
  margin: 18px 0 14px;
  background: rgba(var(--v-border-color), 0.55);
}

.notify-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 10px;
}

.notify-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.variables-box {
  margin-top: 12px;
  padding: 12px;
  border-radius: 10px;
  background: rgba(var(--v-theme-surface-variant), 0.16);
}

.variables-label {
  margin-bottom: 8px;
  color: rgba(var(--v-theme-on-surface), 0.72);
  font-size: 12px;
  font-weight: 600;
}

.variables-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.var-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 8px;
  border: 1px solid rgba(var(--v-border-color), 0.65);
  border-radius: 7px;
  background: rgba(var(--v-theme-surface), 0.7);
  color: rgba(var(--v-theme-on-surface), 0.85);
  font-size: 11px;
  cursor: pointer;
}

.var-chip:hover {
  border-color: rgb(var(--v-theme-primary));
}

.var-chip code,
.template-note code {
  padding: 1px 4px;
  border-radius: 4px;
  background: rgba(var(--v-theme-on-surface), 0.08);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 10.5px;
}

.template-note {
  margin: 10px 0 0;
  color: rgba(var(--v-theme-on-surface), 0.62);
  font-size: 11.5px;
  line-height: 1.55;
}

.sticky-footer {
  position: sticky;
  bottom: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 16px;
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  border-radius: 14px;
  background: rgba(var(--v-theme-surface), 0.94);
  backdrop-filter: blur(8px);
}

.footer-status {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: rgba(var(--v-theme-on-surface), 0.72);
  font-size: 12.5px;
}

.footer-buttons {
  display: flex;
  align-items: center;
  gap: 8px;
}

@media (max-width: 780px) {
  .hero-header {
    flex-direction: column;
  }
  .rules-grid,
  .safety-grid,
  .schedule-box {
    grid-template-columns: minmax(0, 1fr);
  }
  .full-row {
    grid-column: auto;
  }
}
</style>
