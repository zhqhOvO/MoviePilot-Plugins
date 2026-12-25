import test from 'node:test'
import assert from 'node:assert/strict'
import {
  DEFAULT_CONFIG,
  buildDirectoryPickerRequest,
  describeCron,
  detectMappingIssues,
  filterDetailRows,
  filterStorageOptions,
  formatDuration,
  formatFileSize,
  getNewestCandidateIdentity,
  parseMappings,
  progressPhaseLabel,
  resolveDirectorySelection,
  serializeMappings,
  statusMeta,
} from './utils.js'

test('读取和保存多组目录映射时保留名称与路径', () => {
  const input = '[{"name":"电影","local":"/strm/movie","remote":"/媒体库/电影"},{"name":"剧集","local":"/strm/tv","remote":"/媒体库/剧集"}]'
  const parsed = parseMappings(input)
  assert.equal(parsed.error, '')
  assert.equal(parsed.mappings.length, 2)
  assert.deepEqual(JSON.parse(serializeMappings(parsed.mappings)), JSON.parse(input))
})

test('损坏的旧映射不被静默覆盖', () => {
  const parsed = parseMappings('{bad json')
  assert.match(parsed.error, /无法读取/)
  assert.equal(parsed.mappings[0].local, '/strm')
})

test('仅显示 MoviePilot 中的 115 存储实例并保留精确实例 ID', () => {
  const options = filterStorageOptions([
    { id: 'local', type: 'local', name: '本地' },
    { id: 'u115-a', type: 'u115', name: '115 主账号' },
    { id: 'u115-a', type: 'u115', name: '重复项' },
  ])
  assert.deepEqual(options.map((item) => item.value), ['u115-a'])
})

test('目录选择请求使用精确存储身份、目录类型、单选和全部实例视图', () => {
  assert.deepEqual(buildDirectoryPickerRequest('u115-main', { storage: 'u115-main', type: 'dir', path: '/媒体库' }), {
    instances: true,
    storage: 'u115-main',
    initial: { storage: 'u115-main', type: 'dir', path: '/媒体库' },
    kind: 'directory',
    multiple: false,
  })
  assert.equal(buildDirectoryPickerRequest('local').storage, 'local')
})

test('只接受所选存储实例内的目录结果；取消或异常不写入映射', () => {
  assert.deepEqual(resolveDirectorySelection({ status: 'completed', success: true, data: [{ storage: 'local', type: 'dir', path: '/strm' }] }, 'local'), { path: '/strm' })
  assert.equal(resolveDirectorySelection({ success: false, code: 'CANCELLED', cancelled: true }, 'local').cancelled, true)
  assert.equal(resolveDirectorySelection({ success: false, code: 'CANCELLED' }, 'local').cancelled, true)
  assert.match(resolveDirectorySelection({ status: 'completed', success: true, data: [{ storage: 'another', type: 'dir', path: '/x' }] }, 'local').error, /存储不一致/)
  assert.match(resolveDirectorySelection({ status: 'completed', success: true, data: [{ storage: 'local', type: 'file', path: '/x' }] }, 'local').error, /不是目录/)
})

test('任务进度阶段显示中文；未知阶段保留原文以便诊断', () => {
  assert.equal(progressPhaseLabel('queued'), '等待任务启动')
  assert.equal(progressPhaseLabel('remote'), '重新扫描远端媒体库')
  assert.equal(progressPhaseLabel('REMOTE'), '重新扫描远端媒体库')
  assert.equal(progressPhaseLabel('remote_delete'), '按选择处理远端文件')
  assert.equal(progressPhaseLabel(''), '准备中')
  assert.equal(progressPhaseLabel('future-phase'), 'future-phase')
})

test('真实清理不再提供演练或隔离模式；真实删除权限仍默认关闭', () => {
  assert.equal(Object.hasOwn(DEFAULT_CONFIG, 'dry_run'), false)
  assert.equal(Object.hasOwn(DEFAULT_CONFIG, 'quarantine_enabled'), false)
  assert.equal(Object.hasOwn(DEFAULT_CONFIG, 'quarantine_dir'), false)
  assert.equal(DEFAULT_CONFIG.allow_delete, false)
  assert.equal(DEFAULT_CONFIG.remote_allow_delete, false)
})

test('映射校验能识别空路径和本地目录重叠', () => {
  const valid = detectMappingIssues([
    { name: '电影', local: '/strm/movies', remote: '/媒体库/电影' },
    { name: '剧集', local: '/strm/tv', remote: '/媒体库/剧集' },
  ])
  assert.equal(valid.hasErrors, false)

  const overlapped = detectMappingIssues([
    { name: '全部', local: '/strm', remote: '/媒体库' },
    { name: '电影', local: '/strm/movies', remote: '/媒体库/电影' },
  ])
  assert.equal(overlapped.hasErrors, true)
  assert.match(overlapped.globalWarnings[0], /重叠/)
})

test('Cron 表达式描述与格式验证', () => {
  assert.deepEqual(describeCron('0 3 * * *'), { valid: true, label: '每天 03:00 自动执行' })
  assert.deepEqual(describeCron('0 */6 * * *'), { valid: true, label: '每 6 小时整点自动执行' })
  assert.equal(describeCron('0 3 *').valid, false)
})

test('格式化耗时与文件大小', () => {
  assert.equal(formatDuration(0.45), '450 ms')
  assert.equal(formatDuration(75), '1 分 15 秒')
  assert.equal(formatDuration(null), '')
  assert.equal(formatFileSize(1536), '1.5 KB')
  assert.equal(formatFileSize(0), '0 B')
  assert.equal(formatFileSize(null), '大小未知')
})

test('远端重复文件可识别最新候选并过滤记录行', () => {
  const newest = getNewestCandidateIdentity([
    { fileid: '2', modify_time: 1000 },
    { fileid: '1', modify_time: 2000 },
  ])
  assert.equal(newest.newestFileid, '1')
  assert.equal(newest.missingTimestamp, false)

  const rows = [
    { section: '扫描', status: 'missing', path: '/strm/MovieA.strm', reason: '远端缺失' },
    { section: '处理', status: 'deleted', path: '/strm/MovieA.strm', reason: '已清理' },
    { section: '扫描', status: 'valid', path: '/strm/MovieB.strm', reason: '' },
  ]
  assert.equal(filterDetailRows(rows, { category: 'cleanup' }).length, 2)
  assert.equal(filterDetailRows(rows, { section: '处理', query: 'moviea' }).length, 1)
  assert.equal(statusMeta('deleted_dir').category, 'directory')
})
