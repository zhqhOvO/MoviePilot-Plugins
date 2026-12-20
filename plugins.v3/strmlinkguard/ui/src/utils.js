export const DEFAULT_CONFIG = Object.freeze({
  enabled: false,
  storage_id: '',
  mappings_json: '[{"name":"主媒体库","local":"/strm","remote":"/媒体库"}]',
  allow_delete: false,
  media_extensions: '.mkv,.mp4,.avi,.m4v,.mov,.wmv,.mpg,.mpeg,.ts,.m2ts,.webm,.flv,.iso',
  sidecar_suffixes: '-mediainfo.json,.mediainfo.json',
  exclude_rules: '',
  schedule_enabled: true,
  schedule_cron: '0 3 * * *',
  quarantine_enabled: false,
  quarantine_dir: '',
  cleanup_empty_dirs: true,
  remote_dedupe_enabled: false,
  remote_allow_delete: false,
  notification_template: '',
  notify: false,
})

export const DEFAULT_MAPPINGS = Object.freeze([
  Object.freeze({ name: '主媒体库', local: '/strm', remote: '/媒体库' }),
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
    return [{ title: name + ' [' + type + '] — ' + id, value: id }]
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
