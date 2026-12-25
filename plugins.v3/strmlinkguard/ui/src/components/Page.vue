<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import ConfirmModal from './ConfirmModal.vue'
import RecordsPanel from './RecordsPanel.vue'
import RemoteDuplicatesPanel from './RemoteDuplicatesPanel.vue'
import { usePluginApi } from '../composables/usePluginApi.js'
import { formatDateTime, formatDuration, progressPhaseLabel } from '../utils.js'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['action', 'switch', 'close'])

const pluginApi = usePluginApi(props)
const state = ref({ status: 'idle', message: '读取任务状态中', progress: {}, scan: {}, apply: {} })
const errorMessage = ref('')
const busy = ref('')
const loading = ref(false)
let timer = null
let disposed = false

const confirmDialog = reactive({
  open: false,
  kind: '',
  title: '',
  description: '',
  highlights: [],
  confirmText: '确认执行',
  tone: 'error',
  payload: null,
})

const running = computed(() => ['queued', 'running', 'stopping'].includes(String(state.value.status || '').toLowerCase()))

const statusLabels = {
  idle: '尚未运行',
  queued: '等待运行',
  running: '正在扫描',
  stopping: '正在停止',
  completed: '任务完成',
  stopped: '已停止',
  failed: '任务失败',
}
const statusLabel = computed(() => statusLabels[String(state.value.status || '').toLowerCase()] || state.value.status || '未知')
const statusColor = computed(() => ({
  running: 'primary',
  queued: 'info',
  stopping: 'warning',
  completed: 'success',
  stopped: 'warning',
  failed: 'error',
}[String(state.value.status || '').toLowerCase()] || 'secondary'))

const modeLabel = computed(() => {
  const mode = String(state.value.mode || '').toLowerCase()
  if (mode === 'preview') return '扫描预览'
  if (mode === 'clean') return '扫描并清理'
  if (mode === 'manual_remote_delete') return '手动远端去重'
  return ''
})

const sourceLabel = computed(() => {
  const source = String(state.value.source || '').toLowerCase()
  if (source === 'manual') return '手动触发'
  if (source === 'scheduled') return '定时任务'
  return ''
})

const percent = computed(() => {
  const total = Number(state.value.progress?.total || 0)
  return total ? Math.max(0, Math.min(100, Math.round((Number(state.value.progress?.done || 0) * 100) / total))) : undefined
})

const duplicateGroups = computed(() => state.value.scan?.manual_remote_groups || [])
const hasScanData = computed(() => Boolean(state.value.scan && Object.keys(state.value.scan).length))
const hasApplyData = computed(() => Boolean(state.value.apply && Object.keys(state.value.apply).length))

async function refresh() {
  if (disposed) return
  if (timer) {
    window.clearTimeout(timer)
    timer = null
  }
  loading.value = true
  try {
    const result = await pluginApi.getStatus()
    if (result && typeof result === 'object') state.value = result
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = '读取状态失败：' + (error?.message || String(error))
  } finally {
    loading.value = false
    if (running.value && !disposed) {
      timer = window.setTimeout(refresh, 1800)
    }
  }
}

async function runPreview() {
  if (running.value || busy.value) return
  busy.value = 'preview'
  errorMessage.value = ''
  try {
    const result = await pluginApi.startPreview()
    if (result?.accepted === false) throw new Error(result.message || '预览任务未能启动')
    await refresh()
  } catch (error) {
    errorMessage.value = '启动预览任务失败：' + (error?.message || String(error))
  } finally {
    busy.value = ''
  }
}

function requestClean() {
  if (running.value || busy.value) return
  confirmDialog.kind = 'clean'
  confirmDialog.title = '确认执行“扫描并清理”'
  confirmDialog.description = '任务将重新完整扫描远端目录，不会直接复用较早的预览快照。'
  confirmDialog.highlights = [
    '仅当设置中开启“允许执行真实删除”时，才会删除确认缺失的本地 STRM 及 mediainfo 文件。',
    '若遇到远端异常、限流或目录遍历不完整，系统会自动按未知处理并保留所有文件。',
    '开启真实删除后，物理删除操作不可撤销。',
  ]
  confirmDialog.confirmText = '开始扫描并清理'
  confirmDialog.tone = 'error'
  confirmDialog.payload = null
  confirmDialog.open = true
}

function requestRemoteDelete({ group, fileids }) {
  if (running.value || busy.value) return
  confirmDialog.kind = 'remote-delete'
  confirmDialog.title = '确认删除所选远端重复文件'
  confirmDialog.description = `将删除「${group.name || '同名媒体'}」中勾选的 ${fileids.length} 个远端文件，并保留未勾选的 ${(group.candidates || []).length - fileids.length} 个文件。`
  confirmDialog.highlights = [
    '删除前会重新列举远端父目录，二次核验 fileid、路径、文件大小与修改时间。',
    '若远端文件状态发生任何变化或身份不匹配，将自动跳过并保留文件。',
    '需要在插件设置中同时开启“允许执行真实删除”与“允许删除远端重复文件”。',
  ]
  confirmDialog.confirmText = `删除 ${fileids.length} 个远端文件`
  confirmDialog.tone = 'error'
  confirmDialog.payload = { group, fileids }
  confirmDialog.open = true
}

function closeConfirm() {
  if (busy.value) return
  confirmDialog.open = false
}

async function handleConfirm() {
  if (running.value || busy.value) return
  const kind = confirmDialog.kind
  const payload = confirmDialog.payload
  errorMessage.value = ''

  if (kind === 'clean') {
    busy.value = 'clean'
    try {
      const result = await pluginApi.startClean()
      if (result?.accepted === false) throw new Error(result.message || '清理任务未能启动')
      confirmDialog.open = false
      await refresh()
    } catch (error) {
      confirmDialog.open = false
      errorMessage.value = '启动清理任务失败：' + (error?.message || String(error))
    } finally {
      busy.value = ''
    }
    return
  }

  if (kind === 'remote-delete' && payload) {
    busy.value = 'remote:' + payload.group.group_id
    try {
      const result = await pluginApi.deleteRemoteDuplicates({
        groupId: payload.group.group_id,
        fileids: payload.fileids,
      })
      if (result?.accepted === false) throw new Error(result.message || '远端删除任务未能启动')
      confirmDialog.open = false
      await refresh()
    } catch (error) {
      confirmDialog.open = false
      errorMessage.value = '删除所选远端文件失败：' + (error?.message || String(error))
    } finally {
      busy.value = ''
    }
  }
}

async function stop() {
  if (!running.value || busy.value) return
  busy.value = 'stop'
  try {
    const result = await pluginApi.stopJob()
    if (result?.accepted === false) throw new Error(result.message || '停止请求未接受')
    await refresh()
  } catch (error) {
    errorMessage.value = '停止任务失败：' + (error?.message || String(error))
  } finally {
    busy.value = ''
  }
}

onMounted(refresh)
onUnmounted(() => {
  disposed = true
  if (timer) window.clearTimeout(timer)
})
</script>

<template>
  <div class="guard-page">
    <header class="page-header">
      <div>
        <div class="page-eyebrow">STRM SYNC ASSISTANT · WORKSPACE</div>
        <h2>扫描与清理控制台</h2>
        <p>仅在 MoviePilot 完整列举远端目录后判断文件状态；任何未知、异常或匹配歧义均默认保留。</p>
      </div>
      <div class="header-actions">
        <v-btn color="primary" variant="tonal" size="small" prepend-icon="mdi-cog-outline" @click="emit('switch')">
          进入设置
        </v-btn>
        <v-chip :color="statusColor" variant="tonal" size="small">{{ statusLabel }}</v-chip>
      </div>
    </header>

    <v-alert v-if="errorMessage" type="error" variant="tonal" density="comfortable" closable @click:close="errorMessage = ''">
      {{ errorMessage }}
    </v-alert>

    <section class="panel run-panel">
      <div class="run-heading">
        <div class="run-icon" :class="{ spinning: running }">
          <v-icon>{{ running ? 'mdi-sync' : 'mdi-shield-check-outline' }}</v-icon>
        </div>
        <div class="run-copy">
          <div class="run-title-row">
            <h3>{{ running ? '后台任务正在运行' : (state.message || '就绪') }}</h3>
            <v-chip v-if="modeLabel" size="x-small" variant="tonal" color="primary">{{ modeLabel }}</v-chip>
            <v-chip v-if="sourceLabel" size="x-small" variant="tonal">{{ sourceLabel }}</v-chip>
          </div>
          <div class="run-meta">
            <span v-if="state.started_at">开始时间：{{ formatDateTime(state.started_at) }}</span>
            <span v-else>先点击“扫描预览”检查拟处理清单，确认安全后再执行清理。</span>
            <span v-if="state.elapsed_seconds != null">· 耗时 {{ formatDuration(state.elapsed_seconds) }}</span>
          </div>
        </div>
        <v-spacer />
        <v-btn variant="outlined" size="small" prepend-icon="mdi-refresh" :loading="loading" @click="refresh">
          刷新状态
        </v-btn>
      </div>

      <div v-if="running" class="progress-box">
        <div class="progress-label">
          <span>{{ progressPhaseLabel(state.progress?.phase) }}</span>
          <span>
            {{ state.progress?.done || 0 }}
            <template v-if="state.progress?.total"> / {{ state.progress.total }}</template>
            <template v-if="percent !== undefined"> · {{ percent }}%</template>
          </span>
        </div>
        <v-progress-linear :model-value="percent" :indeterminate="percent === undefined" color="primary" rounded height="8" />
      </div>

      <div class="actions">
        <v-btn
          color="primary"
          variant="tonal"
          prepend-icon="mdi-magnify-scan"
          :loading="busy === 'preview'"
          :disabled="running || Boolean(busy)"
          @click="runPreview"
        >
          扫描预览（不删除）
        </v-btn>
        <v-btn
          color="error"
          variant="flat"
          prepend-icon="mdi-trash-can-outline"
          :loading="busy === 'clean'"
          :disabled="running || Boolean(busy)"
          @click="requestClean"
        >
          扫描并清理
        </v-btn>
        <v-btn
          v-if="running"
          color="warning"
          variant="outlined"
          prepend-icon="mdi-stop-circle-outline"
          :loading="busy === 'stop'"
          :disabled="Boolean(busy)"
          @click="stop"
        >
          停止任务
        </v-btn>
      </div>
    </section>

    <section v-if="hasScanData" class="metrics-grid">
      <article class="metric-card">
        <span class="metric-label">扫描 STRM</span>
        <strong class="metric-value">{{ state.scan.scanned || 0 }}</strong>
      </article>
      <article class="metric-card">
        <span class="metric-label">远端有效</span>
        <strong class="metric-value good">{{ state.scan.valid || 0 }}</strong>
      </article>
      <article class="metric-card">
        <span class="metric-label">确认缺失</span>
        <strong class="metric-value bad">{{ state.scan.missing || 0 }}</strong>
      </article>
      <article class="metric-card">
        <span class="metric-label">跳过 / 未知</span>
        <strong class="metric-value warn">{{ Number(state.scan.skipped || 0) + Number(state.scan.unknown_mappings || 0) }}</strong>
      </article>
      <article v-if="hasApplyData && state.mode !== 'manual_remote_delete'" class="metric-card">
        <span class="metric-label">{{ state.apply.dry_run ? '拟处理文件' : '已处理文件' }}</span>
        <strong class="metric-value">{{ state.apply.dry_run ? (state.scan.candidate_files || 0) : (state.apply.deleted_files || 0) }}</strong>
      </article>
      <article v-if="hasApplyData" class="metric-card">
        <span class="metric-label">清理空文件夹</span>
        <strong class="metric-value">{{ state.apply.deleted_dirs || 0 }}</strong>
      </article>
      <article v-if="state.scan.remote_duplicate_candidates" class="metric-card">
        <span class="metric-label">远端旧重复候选</span>
        <strong class="metric-value warn">{{ state.scan.remote_duplicate_candidates }}</strong>
      </article>
      <article
        v-if="hasApplyData && (state.apply.remote_candidate_files || state.apply.remote_deleted_files || state.apply.remote_skipped)"
        class="metric-card"
      >
        <span class="metric-label">{{ state.apply.remote_dry_run ? '拟处理远端重复' : '已处理远端重复' }}</span>
        <strong class="metric-value">{{ state.apply.remote_dry_run ? (state.apply.remote_candidate_files || 0) : (state.apply.remote_deleted_files || 0) }}</strong>
      </article>
    </section>

    <RemoteDuplicatesPanel
      :groups="duplicateGroups"
      :truncated="Boolean(state.scan?.manual_remote_groups_truncated)"
      :running="running"
      :busy-key="busy"
      @request-delete="requestRemoteDelete"
    />

    <RecordsPanel
      :scan-details="state.scan?.details || []"
      :apply-details="state.apply?.details || []"
      :finished-at="state.finished_at || ''"
      :truncated="Boolean(state.scan?.details_truncated || state.apply?.details_truncated)"
    />

    <v-alert type="info" variant="tonal" density="compact" prepend-icon="mdi-shield-lock-outline">
      安全边界：执行清理前都会重新扫描远端目录；若遇鉴权失败、超时、限流、遍历不完整、路径越界或配对歧义，将按未知状态跳过并保留文件。
    </v-alert>

    <ConfirmModal
      :open="confirmDialog.open"
      :title="confirmDialog.title"
      :description="confirmDialog.description"
      :highlights="confirmDialog.highlights"
      :confirm-text="confirmDialog.confirmText"
      :tone="confirmDialog.tone"
      :loading="Boolean(busy)"
      @confirm="handleConfirm"
      @cancel="closeConfirm"
    />
  </div>
</template>

<style scoped>
.guard-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 4px 2px 12px;
  color: rgb(var(--v-theme-on-surface));
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  padding: 6px 4px 2px;
}

.page-eyebrow {
  color: rgb(var(--v-theme-primary));
  font-size: 10.5px;
  font-weight: 750;
  letter-spacing: 0.14em;
}

.page-header h2 {
  margin: 4px 0 5px;
  font-size: 21px;
  font-weight: 700;
  letter-spacing: -0.02em;
}

.page-header p {
  margin: 0;
  color: rgba(var(--v-theme-on-surface), 0.65);
  font-size: 13px;
  line-height: 1.5;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: 0 0 auto;
}

.panel {
  min-width: 0;
  padding: 18px 20px;
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  border-radius: 16px;
  background: rgba(var(--v-theme-surface), 0.78);
}

.run-heading {
  display: flex;
  align-items: center;
  gap: 12px;
}

.run-icon {
  display: grid;
  width: 40px;
  height: 40px;
  flex: 0 0 40px;
  place-items: center;
  border-radius: 12px;
  color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.12);
}

.run-icon.spinning :deep(.v-icon) {
  animation: guard-spin 1.6s linear infinite;
}

@keyframes guard-spin {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}

.run-copy {
  min-width: 0;
}

.run-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 4px;
}

.run-title-row h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
}

.run-meta {
  color: rgba(var(--v-theme-on-surface), 0.64);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.progress-box {
  margin-top: 15px;
}

.progress-label {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 7px;
  color: rgba(var(--v-theme-on-surface), 0.74);
  font-size: 12px;
}

.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 16px;
}

.metrics-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(135px, 1fr));
  gap: 10px;
}

.metric-card {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 6px;
  padding: 14px 16px;
  border: 1px solid rgba(var(--v-border-color), 0.7);
  border-radius: 13px;
  background: rgba(var(--v-theme-surface), 0.72);
}

.metric-label {
  color: rgba(var(--v-theme-on-surface), 0.64);
  font-size: 11.5px;
}

.metric-value {
  font-size: 24px;
  font-weight: 700;
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
}

.metric-value.good {
  color: rgb(var(--v-theme-success));
}

.metric-value.bad {
  color: rgb(var(--v-theme-error));
}

.metric-value.warn {
  color: rgb(var(--v-theme-warning));
}

@media (max-width: 680px) {
  .page-header {
    flex-direction: column;
  }
  .header-actions {
    align-self: flex-end;
  }
  .run-heading {
    flex-wrap: wrap;
  }
  .run-heading > .v-spacer {
    display: none;
  }
  .actions {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
