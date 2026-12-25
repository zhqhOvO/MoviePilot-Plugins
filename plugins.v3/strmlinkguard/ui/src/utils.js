export const DEFAULT_MEDIA_EXTENSIONS = '.mkv,.mp4,.avi,.m4v,.mov,.wmv,.mpg,.mpeg,.ts,.m2ts,.webm,.flv,.iso'
export const DEFAULT_SIDECAR_SUFFIXES = '-mediainfo.json,.mediainfo.json'

export const DEFAULT_NOTIFICATION_TEMPLATE = `{% if not dry_run %}
【处理结果】
• 已删除 STRM：{{ deleted_strm|count }}
• 已删除文件总数：{{ deleted_files|count }}（含 STRM 和配套文件）
• 已清理空文件夹：{{ deleted_dirs|count }}
{% if remote_deleted_files or remote_already_missing or remote_skipped %}
• 已删除远端旧重复文件：{{ remote_deleted_files|count }}
• 远端已不存在：{{ remote_already_missing|count }}
• 远端跳过：{{ remote_skipped|count }}
{% endif %}
{% endif %}`

export const DEFAULT_CONFIG = Object.freeze({
  enabled: false,
  storage_id: '',
  mappings_json: '[{"name":"主媒体库","local":"/strm","remote":"/媒体库"}]',
  allow_delete: false,
  media_extensions: DEFAULT_MEDIA_EXTENSIONS,
  sidecar_suffixes: DEFAULT_SIDECAR_SUFFIXES,
  exclude_rules: '',
  schedule_enabled: true,
  schedule_cron: '0 3 * * *',
  cleanup_empty_dirs: true,
  remote_dedupe_enabled: false,
  remote_allow_delete: false,
  notification_template: '',
  notify: false,
})

export const DEFAULT_MAPPINGS = Object.freeze([
  Object.freeze({ name: '主媒体库', local: '/strm', remote: '/媒体库' }),
])

export const CRON_PRESETS = Object.freeze([
  { label: '每天 03:00', value: '0 3 * * *' },
  { label: '每 6 小时', value: '0 */6 * * *' },
  { label: '每 12 小时', value: '0 */12 * * *' },
  { label: '每周一 04:00', value: '0 4 * * 1' },
])

export const TEMPLATE_VARIABLES = Object.freeze([
  { key: 'source_label', label: '触发来源', snippet: '{{ source_label }}' },
  { key: 'mode_label', label: '执行模式', snippet: '{{ mode_label }}' },
  { key: 'scanned', label: '扫描 STRM', snippet: '{{ scanned|count }}' },
  { key: 'valid', label: '远端有效', snippet: '{{ valid|count }}' },
  { key: 'missing', label: '确认缺失', snippet: '{{ missing|count }}' },
  { key: 'skipped_total', label: '跳过/未知', snippet: '{{ skipped_total|count }}' },
  { key: 'candidate_files', label: '拟处理文件', snippet: '{{ candidate_files|count }}' },
  { key: 'deleted_strm', label: '已删 STRM', snippet: '{{ deleted_strm|count }}' },
  { key: 'deleted_files', label: '已删总文件', snippet: '{{ deleted_files|count }}' },
  { key: 'deleted_dirs', label: '清理空目录', snippet: '{{ deleted_dirs|count }}' },
  { key: 'remote_duplicate_candidates', label: '远端重复候选', snippet: '{{ remote_duplicate_candidates|count }}' },
  { key: 'remote_deleted_files', label: '已删远端重复', snippet: '{{ remote_deleted_files|count }}' },
])

export function progressPhaseLabel(phase) {
  const key = String(phase ?? '').trim().toLowerCase()
  const labels = {
    idle: '准备中',
    queued: '等待任务启动',
    remote: '重新扫描远端媒体库',
    remote_delete: '按选择处理远端文件',
  }
  return labels[key] || String(phase || '准备中')
}

export function parseMappings(raw) {
  try {
    const parsed = typeof raw === 'string' ? JSON.parse(raw) : raw
    if (!Array.isArray(parsed)) throw new Error('映射内容必须是数组')
    const mappings = parsed.map((item, index) => {
      if (!item || typeof item !== 'object' || Array.isArray(item)) {
        throw new Error('第 ' + (index + 1) + ' 组映射格式无效')
      }
      return {
        name: String(item.name ?? '映射 ' + (index + 1)),
        local: String(item.local ?? ''),
        remote: String(item.remote ?? ''),
      }
    })
    return { mappings, error: '' }
  } catch (error) {
    return {
      mappings: DEFAULT_MAPPINGS.map((item) => ({ ...item })),
      error: '已有目录映射无法读取：' + (error?.message || String(error)) + '。请检查后重试，或明确选择“恢复默认映射”。',
    }
  }
}

export function serializeMappings(mappings) {
  return JSON.stringify(mappings.map((item) => ({
    name: String(item.name ?? '').trim(),
    local: String(item.local ?? '').trim(),
    remote: String(item.remote ?? '').trim(),
  })))
}

export function filterStorageOptions(storages) {
  if (!Array.isArray(storages)) return []
  const seen = new Set()
  return storages.flatMap((storage) => {
    const id = String(storage?.id ?? storage?.storage ?? '').trim()
    const type = String(storage?.type ?? '')
    const name = String(storage?.name ?? id)
    if (!id || seen.has(id) || !/115/i.test(id + ' ' + type + ' ' + name)) return []
    seen.add(id)
    return [{ title: name + ' [' + type + '] — ' + id, value: id, name, type }]
  })
}

export function buildDirectoryPickerRequest(storage, initial) {
  return {
    instances: true,
    storage: String(storage),
    initial: initial || undefined,
    kind: 'directory',
    multiple: false,
  }
}

export function resolveDirectorySelection(result, expectedStorage) {
  const status = String(result?.status ?? '').toUpperCase()
  const code = String(result?.code ?? '').toUpperCase()
  if (status === 'CANCELLED' || code === 'CANCELLED' || result?.cancelled === true) return { cancelled: true }
  if (!result || result.success === false || (status && status !== 'COMPLETED')) {
    return { error: String(result?.message || result?.error || 'MoviePilot 目录选择器没有返回成功结果') }
  }

  const data = result.data
  const item = Array.isArray(data) ? data[0] : data
  if (!item || typeof item !== 'object') return { error: '没有选择目录' }
  if (String(item.storage ?? '') !== String(expectedStorage)) {
    return { error: '选择结果所属存储与当前选定存储不一致，已拒绝保存' }
  }
  if (!['dir', 'directory', 'folder'].includes(String(item.type ?? '').toLowerCase())) {
    return { error: 'MoviePilot 返回的条目不是目录，已拒绝保存' }
  }
  const path = String(item.path ?? '').trim()
  if (!path) return { error: 'MoviePilot 返回的目录没有有效路径' }
  return { path }
}

function normalizePathForCheck(raw) {
  const replaced = String(raw || '').trim().replace(/\\/g, '/')
  if (!replaced) return ''
  if (replaced === '/') return '/'
  return replaced.replace(/\/+$/, '')
}

function isPathNested(a, b) {
  if (!a || !b) return false
  const na = a.toLowerCase()
  const nb = b.toLowerCase()
  if (na === nb) return true
  if (na === '/' || nb === '/') return true
  return na.startsWith(nb + '/') || nb.startsWith(na + '/')
}

export function detectMappingIssues(mappings) {
  if (!Array.isArray(mappings) || !mappings.length) {
    return { hasErrors: true, globalWarnings: ['至少需要配置一组目录映射。'], byIndex: {} }
  }
  const byIndex = {}
  const globalWarnings = []
  const normalizedLocals = mappings.map((m) => normalizePathForCheck(m?.local))

  mappings.forEach((mapping, index) => {
    const issues = []
    if (!String(mapping?.local || '').trim()) issues.push('未填写本地 STRM 目录')
    if (!String(mapping?.remote || '').trim()) issues.push('未填写 115 网盘目录')
    if (issues.length) byIndex[index] = issues
  })

  for (let i = 0; i < normalizedLocals.length; i += 1) {
    for (let j = i + 1; j < normalizedLocals.length; j += 1) {
      if (normalizedLocals[i] && normalizedLocals[j] && isPathNested(normalizedLocals[i], normalizedLocals[j])) {
        const msg = `映射 #${i + 1} 与映射 #${j + 1} 的本地目录存在重叠或包含关系，后端扫描会拒绝重叠的本地根目录。`
        globalWarnings.push(msg)
        byIndex[i] = [...(byIndex[i] || []), '本地目录与其他映射重叠']
        byIndex[j] = [...(byIndex[j] || []), '本地目录与其他映射重叠']
      }
    }
  }

  return {
    hasErrors: Object.keys(byIndex).length > 0 || globalWarnings.length > 0,
    globalWarnings,
    byIndex,
  }
}

export function describeCron(expr) {
  const raw = String(expr || '').trim()
  if (!raw) return { valid: false, label: '请填写 5 段 Cron 表达式' }
  const parts = raw.split(/\s+/)
  if (parts.length !== 5) {
    return { valid: false, label: `当前为 ${parts.length} 段，需要标准 5 段（分 时 日 月 周）` }
  }
  const fieldRe = /^[\d*,/-]+$/
  if (parts.some((p) => !fieldRe.test(p))) {
    return { valid: false, label: '表达式包含无效字符' }
  }
  const [min, hour, dom, mon, dow] = parts
  const pad = (n) => String(n).padStart(2, '0')
  if (/^\d+$/.test(min) && /^\d+$/.test(hour) && dom === '*' && mon === '*' && dow === '*') {
    return { valid: true, label: `每天 ${pad(hour)}:${pad(min)} 自动执行` }
  }
  if (/^\*\/\d+$/.test(min) && hour === '*' && dom === '*' && mon === '*' && dow === '*') {
    return { valid: true, label: `每 ${min.slice(2)} 分钟自动执行` }
  }
  if (min === '0' && /^\*\/\d+$/.test(hour) && dom === '*' && mon === '*' && dow === '*') {
    return { valid: true, label: `每 ${hour.slice(2)} 小时整点自动执行` }
  }
  const weekNames = { '0': '周日', '1': '周一', '2': '周二', '3': '周三', '4': '周四', '5': '周五', '6': '周六', '7': '周日' }
  if (/^\d+$/.test(min) && /^\d+$/.test(hour) && dom === '*' && mon === '*' && weekNames[dow]) {
    return { valid: true, label: `每${weekNames[dow]} ${pad(hour)}:${pad(min)} 自动执行` }
  }
  return { valid: true, label: `5 段定时规则已就绪：${parts.join(' ')}` }
}

export function formatDateTime(value) {
  if (value === null || value === undefined || value === '') return '—'
  const date = value instanceof Date ? value : new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
}

export function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || seconds === '') return ''
  const num = Number(seconds)
  if (!Number.isFinite(num) || num < 0) return ''
  if (num < 1) return `${Math.round(num * 1000)} ms`
  if (num < 60) return `${Number(num.toFixed(1))} 秒`
  const totalSec = Math.round(num)
  const hours = Math.floor(totalSec / 3600)
  const mins = Math.floor((totalSec % 3600) / 60)
  const secs = totalSec % 60
  if (hours > 0) return `${hours} 小时 ${mins} 分 ${secs} 秒`
  return `${mins} 分 ${secs} 秒`
}

export function formatFileSize(value) {
  if (value === null || value === undefined || value === '') return '大小未知'
  const size = Number(value)
  if (!Number.isFinite(size) || size < 0) return '大小未知'
  if (size < 1024) return `${size} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let scaled = size / 1024
  let unit = units[0]
  for (let index = 1; scaled >= 1024 && index < units.length; index += 1) {
    scaled /= 1024
    unit = units[index]
  }
  return `${Number(scaled.toFixed(scaled >= 100 ? 0 : 1))} ${unit}`
}

export function formatRemoteModifiedTime(item) {
  const value = item?.modify_time_ns != null
    ? Number(item.modify_time_ns) / 1000000
    : item?.modify_time != null ? Number(item.modify_time) * 1000 : NaN
  if (!Number.isFinite(value)) return '修改时间未知'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '修改时间未知' : formatDateTime(date)
}

function candidateTimestampNs(item) {
  if (item?.modify_time_ns != null && Number.isFinite(Number(item.modify_time_ns))) {
    return BigInt(Math.trunc(Number(item.modify_time_ns)))
  }
  if (item?.modify_time != null && Number.isFinite(Number(item.modify_time))) {
    return BigInt(Math.round(Number(item.modify_time) * 1_000_000_000))
  }
  return null
}

export function getNewestCandidateIdentity(candidates) {
  if (!Array.isArray(candidates) || candidates.length < 2) {
    return { newestFileid: null, missingTimestamp: true, hasTie: false }
  }
  const timed = []
  for (const item of candidates) {
    const fileid = String(item?.fileid || '').trim()
    const ts = candidateTimestampNs(item)
    if (!fileid || ts === null) {
      return { newestFileid: null, missingTimestamp: true, hasTie: false }
    }
    timed.push({ fileid, ts })
  }
  timed.sort((a, b) => {
    if (a.ts !== b.ts) return b.ts > a.ts ? 1 : -1
    return a.fileid < b.fileid ? -1 : a.fileid > b.fileid ? 1 : 0
  })
  const hasTie = timed.length >= 2 && timed[0].ts === timed[1].ts
  return { newestFileid: timed[0].fileid, missingTimestamp: false, hasTie }
}

const STATUS_META_MAP = {
  missing: { label: '远端缺失', color: 'error', category: 'cleanup' },
  would_delete: { label: '预览拟删', color: 'warning', category: 'cleanup' },
  deleted: { label: '已删除', color: 'error', category: 'cleanup' },
  already_missing: { label: '已不存在', color: 'secondary', category: 'cleanup' },
  remote_duplicate: { label: '远端重复', color: 'warning', category: 'duplicate' },
  would_delete_remote: { label: '预览远端拟删', color: 'warning', category: 'duplicate' },
  remote_deleted: { label: '已删远端', color: 'error', category: 'duplicate' },
  remote_already_missing: { label: '远端已缺失', color: 'secondary', category: 'duplicate' },
  deleted_dir: { label: '已删空目录', color: 'info', category: 'directory' },
  kept_dir: { label: '保留非空目录', color: 'secondary', category: 'directory' },
  skipped: { label: '已跳过', color: 'warning', category: 'attention' },
  unknown: { label: '状态未知', color: 'warning', category: 'attention' },
  stopped: { label: '已停止', color: 'warning', category: 'attention' },
  valid: { label: '远端有效', color: 'success', category: 'normal' },
  excluded: { label: '已排除', color: 'secondary', category: 'normal' },
}

export function statusMeta(status) {
  const key = String(status || '').trim()
  return STATUS_META_MAP[key] || { label: key || '—', color: 'primary', category: 'attention' }
}

export function filterDetailRows(rows, { category = 'all', section = 'all', query = '' } = {}) {
  if (!Array.isArray(rows)) return []
  const needle = String(query || '').trim().toLowerCase()
  return rows.filter((row) => {
    if (section !== 'all' && row?.section !== section) return false
    const meta = statusMeta(row?.status)
    if (category !== 'all' && meta.category !== category) return false
    if (!needle) return true
    const haystack = [
      row?.path,
      row?.mapping,
      row?.relative,
      row?.reason,
      row?.remote_retained,
      row?.retained,
      ...(Array.isArray(row?.files) ? row.files : []),
      ...(Array.isArray(row?.companions) ? row.companions : []),
      ...(Array.isArray(row?.remote_delete_candidates) ? row.remote_delete_candidates : []),
    ]
      .filter(Boolean)
      .join(' ')
      .toLowerCase()
    return haystack.includes(needle)
  })
}
