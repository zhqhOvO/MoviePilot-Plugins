<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { progressPhaseLabel } from '../utils.js'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['action', 'switch', 'close'])

const pluginId = computed(() => props.sourcePluginId || props.pluginId || 'strmlinkguard')
const state = ref({ status: 'idle', message: '读取任务状态中', progress: {}, scan: {}, apply: {} })
const errorMessage = ref('')
const busy = ref('')
const loading = ref(false)
const remoteSelections = ref({})
let timer = null
let disposed = false

const running = computed(() => ['queued', 'running', 'stopping'].includes(String(state.value.status || '').toLowerCase()))
const statusLabels = { idle: '尚未运行', queued: '等待运行', running: '正在扫描', stopping: '正在停止', completed: '任务完成', stopped: '已停止', failed: '任务失败' }
const statusLabel = computed(() => statusLabels[String(state.value.status || '').toLowerCase()] || state.value.status || '未知')
const statusColor = computed(() => ({ running: 'primary', queued: 'info', stopping: 'warning', completed: 'success', stopped: 'warning', failed: 'error' }[String(state.value.status || '').toLowerCase()] || 'secondary'))
const percent = computed(() => {
  const total = Number(state.value.progress?.total || 0)
  return total ? Math.max(0, Math.min(100, Math.round(Number(state.value.progress?.done || 0) * 100 / total))) : undefined
})
const rows = computed(() => [
  ...(state.value.scan?.details || []).map((item) => ({ ...item, section: '扫描' })),
  ...(state.value.apply?.details || []).map((item) => ({ ...item, section: '处理' })),
].slice(-200).reverse())
const duplicateGroups = computed(() => state.value.scan?.manual_remote_groups || [])

function unwrap(response) {
  const body = response?.data ?? response
  return body?.data ?? body
}
function request(method, action) {
  if (typeof props.api?.[method] !== 'function') throw new Error('MoviePilot 插件 API 不可用')
  return props.api[method]('plugin/' + encodeURIComponent(pluginId.value) + '/' + action)
}
async function refresh() {
  if (disposed) return
  loading.value = true
  try {
    const result = unwrap(await request('get', 'status'))
    if (result && typeof result === 'object') state.value = result
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = '读取状态失败：' + (error?.message || String(error))
  } finally {
    loading.value = false
    if (running.value && !disposed) timer = window.setTimeout(refresh, 1800)
  }
}
async function start(action) {
  if (running.value || busy.value) return
  if (action === 'clean' && !window.confirm('将重新扫描远端目录，再按当前设置处理本地失效 STRM 和 mediainfo 文件。若已开启对应的真实删除权限，操作不可撤销。是否继续？')) return
  busy.value = action
  errorMessage.value = ''
  try {
    const result = unwrap(await request('post', action))
    if (result?.accepted === false) throw new Error(result.message || '任务未能启动')
    await refresh()
  } catch (error) {
    errorMessage.value = '启动任务失败：' + (error?.message || String(error))
  } finally {
    busy.value = ''
  }
}
function selectedRemoteIds(group) {
  return remoteSelections.value[group.group_id] || []
}
function updateRemoteSelection(group, fileid, checked) {
  const current = new Set(selectedRemoteIds(group))
  if (checked) current.add(String(fileid))
  else current.delete(String(fileid))
  remoteSelections.value = { ...remoteSelections.value, [group.group_id]: [...current] }
}
function remoteModifiedTime(item) {
  const value = item?.modify_time_ns != null
    ? Number(item.modify_time_ns) / 1000000
    : item?.modify_time != null ? Number(item.modify_time) * 1000 : NaN
  if (!Number.isFinite(value)) return '修改时间未知'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '修改时间未知' : date.toLocaleString()
}
function remoteSize(value) {
  const size = Number(value)
  if (!Number.isFinite(size) || size < 0) return '大小未知'
  if (size < 1024) return String(size) + ' B'
  const units = ['KB', 'MB', 'GB', 'TB']
  let scaled = size / 1024
  let unit = units[0]
  for (let index = 1; scaled >= 1024 && index < units.length; index += 1) { scaled /= 1024; unit = units[index] }
  return String(Number(scaled.toFixed(scaled >= 100 ? 0 : 1))) + ' ' + unit
}
async function deleteRemoteGroup(group) {
  if (running.value || busy.value) return
  const ids = selectedRemoteIds(group)
  if (!group.can_delete || !ids.length || ids.length >= (group.candidates || []).length) return
  if (!window.confirm('将只删除本组中勾选的 ' + ids.length + ' 个远端文件，并保留未勾选文件。删除前会重新核验文件身份。继续吗？')) return
  busy.value = 'remote:' + group.group_id
  errorMessage.value = ''
  try {
    const query = new URLSearchParams({ group_id: group.group_id, fileids_json: JSON.stringify(ids), confirm: 'true' })
    const result = unwrap(await request('post', 'remote-delete?' + query.toString()))
    if (result?.accepted === false) throw new Error(result.message || '远端删除任务未能启动')
    await refresh()
  } catch (error) {
    errorMessage.value = '删除所选远端文件失败：' + (error?.message || String(error))
  } finally {
    busy.value = ''
  }
}
async function stop() {
  if (!running.value || busy.value) return
  busy.value = 'stop'
  try {
    const result = unwrap(await request('post', 'stop'))
    if (result?.accepted === false) throw new Error(result.message || '停止请求未接受')
    await refresh()
  } catch (error) {
    errorMessage.value = '停止任务失败：' + (error?.message || String(error))
  } finally {
    busy.value = ''
  }
}
function statusText(value) {
  return ({ missing: '远端缺失', remote_duplicate: '远端重复候选', would_delete: '预览候选', would_delete_remote: '预览远端候选', deleted: '已删除', remote_deleted: '已删除远端文件', deleted_dir: '已删除空文件夹', kept_dir: '文件夹仍有内容，已保留', quarantined: '已隔离', skipped: '已跳过', unknown: '状态未知', valid: '有效', excluded: '已排除', already_missing: '已不存在', remote_already_missing: '远端已不存在', stopped: '已停止' })[value] || value || '—'
}
function rowPath(row) {
  const paths = row.files?.length ? [...row.files] : [row.path || row.mapping || '—', ...(row.companions || [])]
  if (row.remote_retained) paths.push('保留最新：' + row.remote_retained)
  if (row.remote_delete_candidates?.length) paths.push('旧候选：' + row.remote_delete_candidates.join('、'))
  if (row.retained) paths.push('保留：' + row.retained)
  return paths.filter(Boolean).join(' · ')
}
onMounted(refresh)
onUnmounted(() => { disposed = true; if (timer) window.clearTimeout(timer) })
</script>

<template>
  <div class="guard-page">
    <header class="page-header">
      <div><div class="eyebrow">STRM LINK GUARD</div><h2>扫描与清理</h2><p>仅在 MoviePilot 完整列举远端目录后判断文件状态；未知情况会保留。</p></div>
      <div class="header-actions">
        <v-btn color="primary" variant="tonal" size="small" prepend-icon="mdi-cog-outline" @click="emit('switch')">进入设置</v-btn>
        <v-chip :color="statusColor" variant="tonal" size="small">{{ statusLabel }}</v-chip>
      </div>
    </header>
    <v-alert v-if="errorMessage" type="error" variant="tonal" density="comfortable">{{ errorMessage }}</v-alert>

    <section class="panel run-panel">
      <div class="run-heading">
        <div class="run-icon"><v-icon>{{ running ? 'mdi-sync' : 'mdi-shield-check-outline' }}</v-icon></div>
        <div class="run-copy"><h3>{{ running ? '后台任务正在运行' : (state.message || '就绪') }}</h3><p>{{ state.started_at ? '开始时间：' + state.started_at : '先预览拟处理清单，再按需要执行清理。' }}</p></div>
        <v-spacer /><v-btn variant="outlined" prepend-icon="mdi-refresh" :loading="loading" @click="refresh">刷新</v-btn>
      </div>
      <div v-if="running" class="progress-box">
        <div class="progress-label"><span>{{ progressPhaseLabel(state.progress?.phase) }}</span><span>{{ state.progress?.done || 0 }}<template v-if="state.progress?.total"> / {{ state.progress.total }}</template><template v-if="percent !== undefined"> · {{ percent }}%</template></span></div>
        <v-progress-linear :model-value="percent" :indeterminate="percent === undefined" color="primary" rounded height="7" />
      </div>
      <div class="actions">
        <v-btn color="primary" variant="tonal" prepend-icon="mdi-magnify-scan" :loading="busy === 'preview'" :disabled="running || Boolean(busy)" @click="start('preview')">扫描预览（不删除）</v-btn>
        <v-btn color="error" prepend-icon="mdi-trash-can-outline" :loading="busy === 'clean'" :disabled="running || Boolean(busy)" @click="start('clean')">重新扫描并清理</v-btn>
        <v-btn v-if="running" color="warning" variant="outlined" prepend-icon="mdi-stop-circle-outline" :loading="busy === 'stop'" :disabled="Boolean(busy)" @click="stop">停止任务</v-btn>
      </div>
    </section>

    <section v-if="duplicateGroups.length" class="panel duplicates-panel">
      <div class="section-heading"><div><h3>远端同名文件</h3><p>只勾选你确认要删除的文件；每组至少保留一个。删除前会再次核验远端身份。</p></div><v-chip size="small" color="warning" variant="tonal">{{ duplicateGroups.length }} 组</v-chip></div>
      <v-alert type="warning" variant="tonal" density="compact" class="duplicate-safety">手动删除需要在设置中同时开启“允许执行真实删除”和“允许删除远端重复文件”。删除只作用于勾选的 fileid；身份变化、请求异常或目录状态不完整时会保留文件。</v-alert>
      <article v-for="group in duplicateGroups" :key="group.group_id" class="duplicate-group">
        <div class="duplicate-heading"><div class="duplicate-title"><strong>{{ group.name || '同名媒体文件' }}</strong><span>{{ group.mapping_name }} · {{ group.remote_directory }}</span><small>对应本地 STRM：{{ group.relative_strm }}</small></div><span class="candidate-count">{{ (group.candidates || []).length }} 个候选</span></div>
        <div class="duplicate-candidates">
          <label v-for="candidate in group.candidates || []" :key="candidate.fileid || candidate.path" class="duplicate-candidate" :class="{ 'candidate-locked': !group.can_delete }">
            <input type="checkbox" :checked="selectedRemoteIds(group).includes(String(candidate.fileid || ''))" :disabled="running || Boolean(busy) || !group.can_delete || !candidate.fileid" @change="updateRemoteSelection(group, candidate.fileid, $event.target.checked)" />
            <span class="candidate-copy"><strong>{{ candidate.path }}</strong><small>{{ remoteModifiedTime(candidate) }} · {{ remoteSize(candidate.size) }} · fileid {{ candidate.fileid || '不可用' }}</small></span>
            <v-chip size="x-small" color="error" variant="tonal">{{ selectedRemoteIds(group).includes(String(candidate.fileid || '')) ? '待删除' : '保留' }}</v-chip>
          </label>
        </div>
        <div class="duplicate-actions"><span v-if="!group.can_delete" class="duplicate-note">缺少唯一 fileid，不能安全地选择删除。</span><span v-else class="duplicate-note">已选择 {{ selectedRemoteIds(group).length }} 个删除；至少保留 1 个。</span><v-spacer /><v-btn color="error" variant="tonal" prepend-icon="mdi-delete" :loading="busy === 'remote:' + group.group_id" :disabled="running || Boolean(busy) || !group.can_delete || !selectedRemoteIds(group).length || selectedRemoteIds(group).length >= (group.candidates || []).length" @click="deleteRemoteGroup(group)">删除所选文件</v-btn></div>
      </article>
      <div v-if="state.scan?.manual_remote_groups_truncated" class="truncated">重复组较多，仅显示前 {{ duplicateGroups.length }} 组；请分批扫描处理。</div>
    </section>

    <section v-if="state.scan && Object.keys(state.scan).length" class="metrics">
      <article class="metric"><span>扫描 STRM</span><strong>{{ state.scan.scanned || 0 }}</strong></article>
      <article class="metric"><span>远端有效</span><strong class="good">{{ state.scan.valid || 0 }}</strong></article>
      <article class="metric"><span>确认缺失</span><strong class="bad">{{ state.scan.missing || 0 }}</strong></article>
      <article class="metric"><span>跳过 / 未知</span><strong>{{ Number(state.scan.skipped || 0) + Number(state.scan.unknown_mappings || 0) }}</strong></article>
      <article v-if="state.apply && Object.keys(state.apply).length && state.mode !== 'manual_remote_delete'" class="metric"><span>{{ state.apply.dry_run ? '拟处理文件' : '已处理文件' }}</span><strong>{{ state.apply.dry_run ? (state.scan.candidate_files || 0) : (Number(state.apply.deleted_files || 0) + Number(state.apply.quarantined_files || 0)) }}</strong></article>
      <article v-if="state.apply && Object.keys(state.apply).length" class="metric"><span>清理空文件夹</span><strong>{{ state.apply.deleted_dirs || 0 }}</strong></article>
      <article v-if="state.scan.remote_duplicate_candidates" class="metric"><span>远端旧重复候选</span><strong>{{ state.scan.remote_duplicate_candidates }}</strong></article>
      <article v-if="state.apply && (state.apply.remote_candidate_files || state.apply.remote_deleted_files || state.apply.remote_skipped)" class="metric"><span>{{ state.apply.remote_dry_run ? '拟处理远端重复文件' : '已处理远端重复文件' }}</span><strong>{{ state.apply.remote_dry_run ? (state.apply.remote_candidate_files || 0) : (state.apply.remote_deleted_files || 0) }}</strong></article>
    </section>

    <section class="panel">
      <div class="section-heading"><div><h3>扫描与处理记录</h3><p>展示最近 200 条记录及跳过原因。</p></div><span v-if="state.finished_at" class="finished">完成：{{ state.finished_at }}</span></div>
      <div v-if="rows.length" class="table-wrap"><table><thead><tr><th>阶段</th><th>状态</th><th>路径 / 映射</th><th>原因</th></tr></thead><tbody>
        <tr v-for="(row, index) in rows" :key="index"><td class="muted">{{ row.section }}</td><td><v-chip size="x-small" :color="['deleted', 'remote_deleted'].includes(row.status) ? 'error' : ['valid', 'remote_duplicate'].includes(row.status) ? 'success' : row.status === 'unknown' || row.status === 'skipped' ? 'warning' : 'primary'" variant="tonal">{{ statusText(row.status) }}</v-chip></td><td class="path">{{ rowPath(row) }}</td><td class="reason">{{ row.reason || '—' }}</td></tr>
      </tbody></table></div>
      <div v-else class="empty"><v-icon>mdi-clipboard-text-search-outline</v-icon><span>还没有扫描记录，点击“扫描预览”开始检查。</span></div>
      <div v-if="state.scan?.details_truncated || state.apply?.details_truncated" class="truncated">详情较多，以上仅显示部分记录；汇总数字为完整统计。</div>
    </section>
    <v-alert type="warning" variant="tonal" density="compact" prepend-icon="mdi-shield-lock-outline">清理会重新扫描远端后再处理；远端鉴权失败、超时、限流、目录遍历不完整、路径不安全或配对歧义时按未知处理并保留文件。远端同名文件可在上方逐个勾选；远端自动按修改时间删除旧文件仍需单独开启对应设置。</v-alert>
  </div>
</template>

<style scoped>
.guard-page{display:flex;flex-direction:column;gap:16px;padding:5px 2px 10px;color:rgb(var(--v-theme-on-surface))}.page-header{display:flex;justify-content:space-between;align-items:flex-start;gap:18px;padding:6px 4px}.header-actions{display:flex;align-items:center;gap:10px;flex:0 0 auto}.page-header h2{margin:3px 0 5px;font-size:21px;font-weight:650}.page-header p,.section-heading p{margin:0;color:rgba(var(--v-theme-on-surface),.65);font-size:13px;line-height:1.5}.eyebrow{color:rgb(var(--v-theme-primary));font-size:10px;font-weight:700;letter-spacing:.16em}.panel{min-width:0;padding:16px 18px;border:1px solid rgba(var(--v-border-color),var(--v-border-opacity));border-radius:13px;background:rgba(var(--v-theme-surface),.74)}.run-heading{display:flex;align-items:center;gap:12px}.run-icon{display:grid;width:38px;height:38px;flex:0 0 38px;place-items:center;border-radius:11px;color:rgb(var(--v-theme-primary));background:rgba(var(--v-theme-primary),.12)}.run-copy{min-width:0}.run-copy h3,.section-heading h3{margin:0 0 3px;font-size:14px;font-weight:650}.run-copy p{margin:0;color:rgba(var(--v-theme-on-surface),.62);font-size:12px;overflow-wrap:anywhere}.progress-box{margin:15px 2px 0}.progress-label{display:flex;justify-content:space-between;gap:10px;margin-bottom:7px;color:rgba(var(--v-theme-on-surface),.7);font-size:11px}.actions{display:flex;flex-wrap:wrap;gap:8px;margin-top:15px}.duplicates-panel{display:flex;flex-direction:column;gap:12px}.duplicate-safety{margin-bottom:2px}.duplicate-group{min-width:0;padding:13px;border:1px solid rgba(var(--v-border-color),.65);border-radius:10px;background:rgba(var(--v-theme-surface-variant),.13)}.duplicate-heading{display:flex;justify-content:space-between;align-items:flex-start;gap:12px}.duplicate-title{display:flex;min-width:0;flex-direction:column;gap:4px}.duplicate-title strong{font-size:13px;overflow-wrap:anywhere}.duplicate-title span,.duplicate-title small,.candidate-copy small,.duplicate-note{color:rgba(var(--v-theme-on-surface),.62);font-size:11px;line-height:1.45;overflow-wrap:anywhere}.candidate-count{white-space:nowrap;color:rgba(var(--v-theme-on-surface),.6);font-size:11px}.duplicate-candidates{display:flex;flex-direction:column;gap:7px;margin-top:11px}.duplicate-candidate{display:flex;align-items:center;gap:10px;min-width:0;padding:9px 10px;border:1px solid rgba(var(--v-border-color),.5);border-radius:8px;background:rgba(var(--v-theme-surface),.5);cursor:pointer}.duplicate-candidate input{width:17px;height:17px;flex:0 0 17px;accent-color:rgb(var(--v-theme-error))}.candidate-locked{opacity:.62;cursor:not-allowed}.candidate-copy{display:flex;min-width:0;flex:1;flex-direction:column;gap:3px}.candidate-copy strong{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:11px;overflow-wrap:anywhere}.duplicate-actions{display:flex;align-items:center;gap:10px;margin-top:10px}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px}.metric{display:flex;min-width:0;flex-direction:column;gap:7px;padding:13px 14px;border:1px solid rgba(var(--v-border-color),.7);border-radius:11px;background:rgba(var(--v-theme-surface),.65)}.metric span{color:rgba(var(--v-theme-on-surface),.63);font-size:11px}.metric strong{font-size:22px;font-weight:650;font-variant-numeric:tabular-nums}.good{color:rgb(var(--v-theme-success))}.bad{color:rgb(var(--v-theme-error))}.section-heading{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:13px}.finished{color:rgba(var(--v-theme-on-surface),.57);font-size:11px;text-align:right}.table-wrap{overflow-x:auto;border:1px solid rgba(var(--v-border-color),.55);border-radius:9px}table{width:100%;border-collapse:collapse;font-size:12px;text-align:left}th{padding:10px 11px;color:rgba(var(--v-theme-on-surface),.68);background:rgba(var(--v-theme-surface-variant),.27);font-size:10px;font-weight:650;white-space:nowrap}td{padding:9px 11px;border-top:1px solid rgba(var(--v-border-color),.45);vertical-align:top;line-height:1.45}.muted{color:rgba(var(--v-theme-on-surface),.58);white-space:nowrap}.path{min-width:160px;max-width:340px;overflow-wrap:anywhere;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:11px}.reason{min-width:180px;color:rgba(var(--v-theme-on-surface),.72)}.empty{display:flex;min-height:94px;flex-direction:column;align-items:center;justify-content:center;gap:7px;color:rgba(var(--v-theme-on-surface),.57);font-size:12px}.truncated{margin-top:10px;color:rgba(var(--v-theme-on-surface),.58);font-size:11px}@media(max-width:640px){.duplicate-actions{flex-wrap:wrap}.duplicate-actions .v-spacer{display:none}.duplicate-actions .v-btn{width:100%}.page-header{flex-direction:column}.header-actions{align-self:flex-end}.run-heading{flex-wrap:wrap}.run-heading>.v-spacer{display:none}.run-heading>.v-btn{margin-left:50px}.actions{flex-direction:column;align-items:stretch}.finished{max-width:150px;overflow-wrap:anywhere}}
</style>
