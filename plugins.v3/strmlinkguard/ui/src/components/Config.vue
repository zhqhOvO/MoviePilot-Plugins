<script setup>
import { computed, inject, onMounted, reactive, ref } from 'vue'
import { buildDirectoryPickerRequest, DEFAULT_CONFIG, DEFAULT_MAPPINGS, filterStorageOptions, parseMappings, resolveDirectorySelection, serializeMappings } from '../utils.js'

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
const infoMessage = ref(legacyQuarantineEnabled ? '旧版“使用隔离目录”功能已移除；为防止升级后从移动文件变为直接物理删除，真实清理权限已关闭。检查扫描结果后可在此页重新开启。' : legacyDryRunEnabled ? '已移除旧版演练模式；为防止升级后意外删除，真实清理权限已关闭。检查扫描结果后可在此页重新开启。' : '')

const supportsFolderPicker = computed(() => Boolean(sdk.value?.supports?.('files.select') && sdk.value?.files?.select))
const selectedStorage = computed(() => storageOptions.value.find((item) => item.value === config.storage_id))
const pluginApiId = computed(() => props.sourcePluginId || props.pluginId || 'strmlinkguard')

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
    if (!config.storage_id && storageOptions.value.length === 1) config.storage_id = storageOptions.value[0].value
    previousStorageId.value = String(config.storage_id || '')
    if (config.storage_id && !storageOptions.value.some((item) => item.value === config.storage_id)) {
      infoMessage.value = '已保存的 115 存储实例当前未出现在 MoviePilot 存储列表中，请重新选择账号。'
    }
    if (!storageOptions.value.length) errorMessage.value = '没有找到已配置的 115 存储实例。请先在 MoviePilot 存储设置中添加并授权 115。'
  } catch (error) {
    errorMessage.value = '读取 MoviePilot 存储列表失败：' + (error?.message || String(error))
  } finally {
    loadingStorages.value = false
  }
}

function pickerInitial(storage, path) {
  const cleanPath = String(path || '').trim()
  return cleanPath ? { storage, path: cleanPath, type: 'dir', name: cleanPath.split(/[\/]/).filter(Boolean).at(-1) || cleanPath } : undefined
}

async function chooseDirectory(index, side) {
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

  const key = index + ':' + side
  busyKey.value = key
  try {
    const result = await sdk.value.files.select(buildDirectoryPickerRequest(storage, pickerInitial(storage, mappings.value[index]?.[side])))
    const resolved = resolveDirectorySelection(result, storage)
    if (resolved.cancelled) return
    if (resolved.error) throw new Error(resolved.error)
    mappings.value[index][side] = resolved.path
  } catch (error) {
    if (String(error?.code || '').toUpperCase() === 'CANCELLED' || error?.cancelled) return
    errorMessage.value = '目录选择失败：' + (error?.message || String(error))
  } finally {
    busyKey.value = ''
  }
}

function addMapping() {
  mappings.value.push({ name: '映射 ' + (mappings.value.length + 1), local: '', remote: '' })
}

function handleStorageChange(value) {
  const nextStorageId = String(value || '')
  if (previousStorageId.value && nextStorageId && previousStorageId.value !== nextStorageId) {
    mappings.value = mappings.value.map((mapping) => ({ ...mapping, remote: '' }))
    infoMessage.value = '115 存储账号已切换。为避免沿用其他账号的目录，请为每组映射重新选择 115 目录后再保存。'
  }
  previousStorageId.value = nextStorageId
}

function removeMapping(index) {
  if (mappings.value.length > 1) mappings.value.splice(index, 1)
}

function restoreDefaults() {
  mappings.value = DEFAULT_MAPPINGS.map((mapping) => ({ ...mapping }))
  mappingError.value = ''
  errorMessage.value = ''
  infoMessage.value = '已恢复默认映射；保存后才会写入配置。'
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
    return
  }
  const cleaned = mappings.value.map((mapping, index) => ({
    name: String(mapping.name || '').trim() || '映射 ' + (index + 1),
    local: String(mapping.local || '').trim(),
    remote: String(mapping.remote || '').trim(),
  }))
  if (!cleaned.length || cleaned.some((mapping) => !mapping.local || !mapping.remote)) {
    errorMessage.value = '每组映射都必须选择或填写本地目录和 115 目录。'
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
  if (typeof props.api?.post !== 'function') {
    errorMessage.value = '当前 MoviePilot 前端不支持插件 API 调用。'
    return
  }
  busyKey.value = 'test-notification'
  try {
    const result = await props.api.post('plugin/' + encodeURIComponent(pluginApiId.value) + '/test-notification')
    const data = result?.data ?? result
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
    <header class="config-header">
      <div>
        <div class="eyebrow">STRM SYNC ASSISTANT</div>
        <h2>目录映射与清理设置</h2>
        <p>通过 MoviePilot 原生目录选择器选择本地目录和 115 目录，插件不会读取或保存 Cookie。</p>
      </div>
      <v-switch v-model="config.enabled" color="primary" label="启用插件" hide-details inset />
    </header>

    <v-alert v-if="errorMessage" class="message" type="error" variant="tonal" density="comfortable">{{ errorMessage }}</v-alert>
    <v-alert v-if="infoMessage" class="message" type="info" variant="tonal" density="comfortable">{{ infoMessage }}</v-alert>

    <section class="section-card storage-card">
      <div class="section-heading">
        <div class="section-icon">01</div>
        <div><h3>115 存储实例</h3><p>选择已在 MoviePilot 中配置 Cookie 的账号。</p></div>
      </div>
      <v-select
        v-model="config.storage_id"
        :items="storageOptions"
        item-title="title"
        item-value="value"
        label="MoviePilot 115 实例"
        placeholder="选择 115 存储实例"
        :loading="loadingStorages"
        :disabled="loadingStorages"
        variant="outlined"
        density="comfortable"
        hide-details="auto"
        @update:model-value="handleStorageChange"
      />
      <div v-if="selectedStorage" class="storage-selected"><span class="status-dot" />当前目录选择将使用：{{ selectedStorage.title }}</div>
    </section>

    <section class="section-card">
      <div class="section-heading mapping-heading">
        <div class="section-icon">02</div>
        <div><h3>本地 ↔ 115 目录映射</h3><p>每组按相对路径对应；新增多个媒体库时可分别添加映射。</p></div>
        <v-spacer />
        <v-btn prepend-icon="mdi-plus" variant="tonal" color="primary" @click="addMapping">添加目录组</v-btn>
      </div>
      <v-alert v-if="mappingError" class="mapping-warning" type="warning" variant="tonal" density="compact">
        {{ mappingError }}
        <template #append><v-btn size="small" variant="text" @click="restoreDefaults">恢复默认映射</v-btn></template>
      </v-alert>

      <div class="mapping-list">
        <article v-for="(mapping, index) in mappings" :key="index" class="mapping-card">
          <div class="mapping-title-row">
            <div class="mapping-number">{{ String(index + 1).padStart(2, '0') }}</div>
            <v-text-field v-model="mapping.name" class="mapping-name" label="映射名称" placeholder="例如：电影库" variant="underlined" density="compact" hide-details />
            <v-btn icon="mdi-close" size="small" variant="text" aria-label="移除映射" :disabled="mappings.length <= 1" @click="removeMapping(index)" />
          </div>

          <div class="directory-grid">
            <div class="directory-field local-field">
              <div class="directory-label"><v-icon size="16">mdi-harddisk</v-icon>本地 STRM 目录</div>
              <div class="directory-control">
                <v-text-field v-model="mapping.local" label="本地目录路径" placeholder="选择本地目录，例如 /strm" variant="outlined" density="compact" hide-details />
                <v-btn class="picker-button" variant="tonal" prepend-icon="mdi-folder-open-outline" :loading="busyKey === index + ':local'" :disabled="Boolean(busyKey)" @click="chooseDirectory(index, 'local')">选择本地目录</v-btn>
              </div>
              <div class="field-hint">使用 MoviePilot 本地存储目录选择器</div>
            </div>

            <div class="mapping-arrow"><v-icon>mdi-arrow-right</v-icon></div>

            <div class="directory-field remote-field">
              <div class="directory-label"><v-icon size="16">mdi-cloud-outline</v-icon>115 网盘媒体库目录</div>
              <div class="directory-control">
                <v-text-field v-model="mapping.remote" label="115 目录路径" placeholder="选择 115 目录，例如 /媒体库" variant="outlined" density="compact" hide-details />
                <v-btn class="picker-button" variant="tonal" color="primary" prepend-icon="mdi-folder-open-outline" :loading="busyKey === index + ':remote'" :disabled="Boolean(busyKey) || !config.storage_id" @click="chooseDirectory(index, 'remote')">选择 115 目录</v-btn>
              </div>
              <div class="field-hint">选择结果会校验属于当前 115 存储实例</div>
            </div>
          </div>
        </article>
      </div>
    </section>

    <section class="section-card">
      <div class="section-heading"><div class="section-icon">03</div><div><h3>扫描规则</h3><p>只处理 STRM 和明确匹配的 mediainfo 配套文件。</p></div></div>
      <div class="form-grid">
        <v-text-field v-model="config.media_extensions" label="远端媒体扩展名" hint="逗号分隔；默认包含 mkv、mp4、avi 等" persistent-hint variant="outlined" density="comfortable" />
        <v-text-field v-model="config.sidecar_suffixes" label="mediainfo 文件后缀" hint="例如 -mediainfo.json,.mediainfo.json" persistent-hint variant="outlined" density="comfortable" />
        <v-textarea v-model="config.exclude_rules" class="full-row" label="排除规则" hint="每行一个 glob，相对于对应本地映射目录，例如：*/预告片/*" persistent-hint rows="3" auto-grow variant="outlined" density="comfortable" />
      </div>
    </section>

    <section class="section-card">
      <div class="section-heading"><div class="section-icon">04</div><div><h3>清理安全</h3><p>扫描预览始终不删除；执行清理时会重新扫描，开启相应删除权限后才会实际处理。</p></div></div>
      <div class="safety-options">
        <div class="safety-option"><v-switch v-model="config.allow_delete" color="error" label="允许执行真实删除" hide-details inset /><span>开启后，“重新扫描并清理”及定时任务会处理本地失效 STRM；远端重复文件另需开启下方开关。关闭时只列出本地候选。</span></div>
        <div class="safety-option"><v-switch v-model="config.cleanup_empty_dirs" color="primary" label="删除后清理空文件夹" hide-details inset /><span>只逐级删除本次处理后变空的目录；目录内还有任何文件或子目录就保留，映射根目录不会删除。</span></div>
        <div class="safety-option"><v-switch v-model="config.remote_dedupe_enabled" color="primary" label="自动按修改时间去重远端媒体" hide-details inset /><span>开启后，仅在“重新扫描并清理”中自动保留修改时间最新的同名文件；修改时间缺失时全部保留，相同时按 fileid 稳定保留一个。关闭自动去重后，仍可在详情页手动选择要删除的重复文件。</span></div>
        <div class="safety-option"><v-switch v-model="config.remote_allow_delete" color="error" label="允许删除远端重复文件" hide-details inset /><span>用于自动去重和手动勾选删除；还必须开启上方真实删除权限，并通过远端身份二次校验。</span></div>
      </div>
    </section>

    <section class="section-card">
      <div class="section-heading"><div class="section-icon">05</div><div><h3>定时任务与通知</h3><p>后台定时执行，不会阻塞 MoviePilot 主程序。</p></div></div>
      <div class="schedule-row">
        <div class="safety-option"><v-switch v-model="config.schedule_enabled" color="primary" label="启用定时任务" hide-details inset /><span>按下方 Cron 规则启动扫描。</span></div>
        <v-text-field v-model="config.schedule_cron" label="Cron 规则" hint="5 段表达式；默认 0 3 * * *（每天 03:00）" persistent-hint variant="outlined" density="comfortable" />
      </div>
      <v-switch v-model="config.notify" class="notify-switch" color="primary" label="任务完成后发送 MoviePilot 通知" hide-details inset />
      <v-textarea v-model="config.notification_template" class="notification-template" label="通知模板（Jinja2）" hint="支持 {{ 变量 }} 和 {% if 条件 %}...{% endif %}；留空使用默认模板。可用变量见下方说明。" persistent-hint rows="10" auto-grow variant="outlined" density="comfortable" />
      <div class="notification-test-row"><v-btn variant="tonal" prepend-icon="mdi-bell-ring-outline" :loading="busyKey === 'test-notification'" :disabled="Boolean(busyKey)" @click="sendTestNotification">发送测试通知</v-btn><span>测试使用已保存的通知模板，不会执行扫描或删除。</span></div>
      <div class="template-help">常用变量：<code>source_label</code>、<code>mode_label</code>、<code>scanned</code>、<code>valid</code>、<code>missing</code>、<code>skipped_total</code>、<code>candidate_files</code>、<code>deleted_strm</code>、<code>deleted_files</code>、<code>deleted_dirs</code>、<code>remote_duplicate_candidates</code>、<code>remote_deleted_files</code>。</div>
      <div class="template-help">此模板仅用于 STRM 链接守卫的清理结果通知；站点/种子通知变量（如 <code>site_name</code>、<code>torrent_title</code>、<code>artist</code>）不由本插件提供。若模板渲染结果为空或语法错误，将自动使用内置模板。</div>
    </section>

    <footer class="config-actions">
      <v-btn variant="text" @click="emit('close')">取消</v-btn>
      <v-btn color="primary" prepend-icon="mdi-content-save-outline" @click="saveConfig">保存配置</v-btn>
    </footer>
  </div>
</template>

<style scoped>
.guard-config { display: flex; flex-direction: column; gap: 18px; padding: 4px 2px 10px; color: rgb(var(--v-theme-on-surface)); }
.config-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 20px; padding: 8px 4px 2px; }
.config-header h2 { margin: 3px 0 5px; font-size: 21px; font-weight: 650; letter-spacing: -.02em; }
.config-header p, .section-heading p { margin: 0; color: rgba(var(--v-theme-on-surface), .65); font-size: 13px; line-height: 1.55; }
.eyebrow { color: rgb(var(--v-theme-primary)); font-size: 10px; font-weight: 700; letter-spacing: .16em; }
.message { margin: 0 2px; }
.section-card { min-width: 0; padding: 18px; border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); border-radius: 14px; background: rgba(var(--v-theme-surface), .74); }
.section-heading { display: flex; align-items: center; gap: 12px; margin-bottom: 16px; }
.section-heading h3 { margin: 0 0 3px; font-size: 15px; font-weight: 650; }
.section-icon { display: grid; width: 34px; height: 34px; flex: 0 0 34px; place-items: center; border-radius: 10px; color: rgb(var(--v-theme-primary)); background: rgba(var(--v-theme-primary), .11); font-size: 11px; font-weight: 750; }
.storage-selected { display: flex; align-items: center; gap: 8px; margin-top: 12px; color: rgba(var(--v-theme-on-surface), .68); font-size: 12px; overflow-wrap: anywhere; }
.status-dot { width: 7px; height: 7px; flex: 0 0 7px; border-radius: 50%; background: rgb(var(--v-theme-success)); }
.mapping-heading { margin-bottom: 12px; }
.mapping-warning { margin-bottom: 12px; }
.mapping-list { display: flex; flex-direction: column; gap: 12px; }
.mapping-card { min-width: 0; padding: 14px; border: 1px solid rgba(var(--v-border-color), .7); border-radius: 11px; background: rgba(var(--v-theme-surface-variant), .18); }
.mapping-title-row { display: flex; align-items: center; gap: 10px; margin-bottom: 13px; }
.mapping-number { color: rgb(var(--v-theme-primary)); font-size: 12px; font-weight: 750; }
.mapping-name { max-width: 320px; }
.directory-grid { display: grid; grid-template-columns: minmax(0, 1fr) 28px minmax(0, 1fr); align-items: center; gap: 10px; }
.directory-field { min-width: 0; padding: 12px; border: 1px solid rgba(var(--v-border-color), .55); border-radius: 9px; background: rgba(var(--v-theme-surface), .58); }
.directory-label { display: flex; align-items: center; gap: 7px; margin-bottom: 10px; font-size: 12px; font-weight: 650; }
.local-field .directory-label { color: rgb(var(--v-theme-secondary)); }
.remote-field .directory-label { color: rgb(var(--v-theme-primary)); }
.directory-control { display: flex; align-items: center; gap: 8px; }
.directory-control .v-input { min-width: 0; flex: 1 1 auto; }
.picker-button { min-height: 40px; flex: 0 0 auto; padding-inline: 10px; font-size: 12px; letter-spacing: 0; }
.field-hint { margin: 7px 2px 0; color: rgba(var(--v-theme-on-surface), .55); font-size: 11px; }
.mapping-arrow { display: grid; place-items: center; color: rgba(var(--v-theme-on-surface), .5); }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 14px; }
.full-row { grid-column: 1 / -1; }
.safety-options { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 15px 20px; align-items: start; }
.safety-option { display: flex; min-width: 0; flex-direction: column; align-items: flex-start; gap: 3px; }
.safety-option span { padding-left: 4px; color: rgba(var(--v-theme-on-surface), .62); font-size: 12px; line-height: 1.45; }
.schedule-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(220px, 1fr); gap: 18px; align-items: center; }
.notify-switch { margin-top: 12px; }
.notification-template { margin-top: 10px; }
.notification-test-row { display: flex; align-items: center; gap: 10px; margin-top: 10px; }
.notification-test-row span { color: rgba(var(--v-theme-on-surface), .62); font-size: 12px; }
.template-help { color: rgba(var(--v-theme-on-surface), .62); font-size: 12px; line-height: 1.55; overflow-wrap: anywhere; }
.template-help code { padding: 1px 4px; border-radius: 4px; background: rgba(var(--v-theme-on-surface), .08); font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 11px; }
.config-actions { display: flex; justify-content: flex-end; gap: 8px; padding: 0 2px 3px; }
@media (max-width: 760px) {
  .config-header { flex-direction: column; }
  .mapping-heading { flex-wrap: wrap; }
  .mapping-heading .v-spacer { display: none; }
  .mapping-heading .v-btn { margin-left: 46px; }
  .directory-grid { grid-template-columns: minmax(0, 1fr); gap: 7px; }
  .mapping-arrow { height: 18px; transform: rotate(90deg); }
  .directory-control { align-items: stretch; flex-direction: column; }
  .picker-button { width: 100%; }
  .form-grid, .safety-options, .schedule-row { grid-template-columns: minmax(0, 1fr); }
  .full-row { grid-column: auto; }
}
</style>
