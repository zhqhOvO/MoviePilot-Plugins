import test from 'node:test'
import assert from 'node:assert/strict'
import { DEFAULT_CONFIG, buildDirectoryPickerRequest, filterStorageOptions, parseMappings, progressPhaseLabel, resolveDirectorySelection, serializeMappings } from './utils.js'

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
