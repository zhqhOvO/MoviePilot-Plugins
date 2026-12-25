<script setup>
import { computed, ref } from 'vue'
import { filterDetailRows, formatDateTime, statusMeta } from '../utils.js'

const props = defineProps({
  scanDetails: { type: Array, default: () => [] },
  applyDetails: { type: Array, default: () => [] },
  finishedAt: { type: String, default: '' },
  truncated: { type: Boolean, default: false },
})

const category = ref('all')
const section = ref('all')
const query = ref('')

const allRows = computed(() => [
  ...(props.scanDetails || []).map((item) => ({ ...item, section: '扫描' })),
  ...(props.applyDetails || []).map((item) => ({ ...item, section: '处理' })),
].slice(-200).reverse())

const categoryCounts = computed(() => {
  const counts = { all: allRows.value.length, cleanup: 0, duplicate: 0, attention: 0, directory: 0, normal: 0 }
  for (const row of allRows.value) {
    const cat = statusMeta(row.status).category
    if (Object.hasOwn(counts, cat)) counts[cat] += 1
  }
  return counts
})

const categories = computed(() => [
  { key: 'all', label: '全部', count: categoryCounts.value.all },
  { key: 'cleanup', label: '缺失 / 清理', count: categoryCounts.value.cleanup },
  { key: 'duplicate', label: '远端重复', count: categoryCounts.value.duplicate },
  { key: 'attention', label: '跳过 / 未知', count: categoryCounts.value.attention },
  { key: 'directory', label: '目录处理', count: categoryCounts.value.directory },
  { key: 'normal', label: '有效 / 排除', count: categoryCounts.value.normal },
])

const filteredRows = computed(() => filterDetailRows(allRows.value, {
  category: category.value,
  section: section.value,
  query: query.value,
}))

function primaryPath(row) {
  if (Array.isArray(row.files) && row.files.length) return row.files[0]
  return row.path || row.mapping || '—'
}

function extraTags(row) {
  const tags = []
  if (Array.isArray(row.files) && row.files.length > 1) {
    for (const f of row.files.slice(1)) tags.push({ label: '配套', value: f })
  }
  if (Array.isArray(row.companions)) {
    for (const c of row.companions) tags.push({ label: '配套', value: c })
  }
  if (row.remote_retained) tags.push({ label: '保留最新', value: row.remote_retained })
  if (row.retained) tags.push({ label: '保留', value: row.retained })
  if (Array.isArray(row.remote_delete_candidates)) {
    for (const d of row.remote_delete_candidates) tags.push({ label: '旧候选', value: d })
  }
  return tags
}
</script>

<template>
  <section class="panel records-panel">
    <div class="records-header">
      <div>
        <h3>扫描与处理记录</h3>
        <p>展示最近 200 条明细，支持按状态分类与路径关键字检索。</p>
      </div>
      <span v-if="finishedAt" class="finished-time">最近完成：{{ formatDateTime(finishedAt) }}</span>
    </div>

    <div v-if="allRows.length" class="toolbar">
      <div class="filter-pills">
        <button
          v-for="item in categories"
          :key="item.key"
          type="button"
          class="filter-pill"
          :class="{ active: category === item.key }"
          @click="category = item.key"
        >
          <span>{{ item.label }}</span>
          <span class="pill-count">{{ item.count }}</span>
        </button>
      </div>

      <div class="toolbar-right">
        <div class="stage-toggle">
          <button type="button" :class="{ active: section === 'all' }" @click="section = 'all'">全部</button>
          <button type="button" :class="{ active: section === '扫描' }" @click="section = '扫描'">扫描</button>
          <button type="button" :class="{ active: section === '处理' }" @click="section = '处理'">处理</button>
        </div>
        <v-text-field
          v-model="query"
          class="search-input"
          placeholder="搜索路径、映射或原因…"
          prepend-inner-icon="mdi-magnify"
          variant="outlined"
          density="compact"
          clearable
          hide-details
        />
      </div>
    </div>

    <div v-if="filteredRows.length" class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>阶段</th>
            <th>状态</th>
            <th>路径与关联文件</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, index) in filteredRows" :key="index">
            <td class="stage-cell">{{ row.section }}</td>
            <td class="status-cell">
              <v-chip size="x-small" :color="statusMeta(row.status).color" variant="tonal">
                {{ statusMeta(row.status).label }}
              </v-chip>
            </td>
            <td class="path-cell">
              <div class="primary-path">{{ primaryPath(row) }}</div>
              <div v-if="extraTags(row).length" class="extra-tags">
                <span v-for="(tag, idx) in extraTags(row)" :key="idx" class="extra-tag">
                  <strong>{{ tag.label }}：</strong>{{ tag.value }}
                </span>
              </div>
            </td>
            <td class="reason-cell">{{ row.reason || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-else-if="allRows.length" class="empty-box">
      <v-icon size="24">mdi-filter-off-outline</v-icon>
      <span>没有符合当前筛选条件的记录。</span>
      <v-btn size="x-small" variant="text" color="primary" @click="category = 'all'; section = 'all'; query = ''">清除筛选</v-btn>
    </div>

    <div v-else class="empty-box">
      <v-icon size="26">mdi-clipboard-text-search-outline</v-icon>
      <span>暂无扫描记录，点击上方“扫描预览（不删除）”开始检查。</span>
    </div>

    <div v-if="truncated" class="truncated-note">
      记录总数超过展示上限，以上仅显示部分明细；上方统计数字为完整结果。
    </div>
  </section>
</template>

<style scoped>
.panel {
  min-width: 0;
  padding: 18px 20px;
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  border-radius: 16px;
  background: rgba(var(--v-theme-surface), 0.78);
}

.records-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.records-header h3 {
  margin: 0 0 3px;
  font-size: 15px;
  font-weight: 650;
}

.records-header p {
  margin: 0;
  color: rgba(var(--v-theme-on-surface), 0.65);
  font-size: 12.5px;
}

.finished-time {
  color: rgba(var(--v-theme-on-surface), 0.6);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}

.toolbar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 12px;
}

.filter-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.filter-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border: 1px solid rgba(var(--v-border-color), 0.65);
  border-radius: 999px;
  background: transparent;
  color: rgba(var(--v-theme-on-surface), 0.78);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.filter-pill:hover {
  border-color: rgba(var(--v-theme-primary), 0.55);
}

.filter-pill.active {
  border-color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.12);
  color: rgb(var(--v-theme-primary));
  font-weight: 600;
}

.pill-count {
  padding: 0 5px;
  border-radius: 999px;
  background: rgba(var(--v-theme-on-surface), 0.08);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.stage-toggle {
  display: inline-flex;
  padding: 2px;
  border: 1px solid rgba(var(--v-border-color), 0.65);
  border-radius: 9px;
  background: rgba(var(--v-theme-surface-variant), 0.22);
}

.stage-toggle button {
  padding: 4px 10px;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: rgba(var(--v-theme-on-surface), 0.68);
  font-size: 12px;
  cursor: pointer;
}

.stage-toggle button.active {
  background: rgb(var(--v-theme-surface));
  color: rgb(var(--v-theme-on-surface));
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.12);
}

.search-input {
  min-width: 220px;
  flex: 1 1 240px;
}

.table-wrap {
  overflow-x: auto;
  border: 1px solid rgba(var(--v-border-color), 0.58);
  border-radius: 10px;
}

table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  text-align: left;
}

th {
  padding: 10px 12px;
  background: rgba(var(--v-theme-surface-variant), 0.28);
  color: rgba(var(--v-theme-on-surface), 0.7);
  font-size: 11px;
  font-weight: 650;
  white-space: nowrap;
}

td {
  padding: 10px 12px;
  border-top: 1px solid rgba(var(--v-border-color), 0.45);
  vertical-align: top;
  line-height: 1.5;
}

.stage-cell,
.status-cell {
  white-space: nowrap;
}

.stage-cell {
  color: rgba(var(--v-theme-on-surface), 0.62);
}

.path-cell {
  min-width: 210px;
  max-width: 400px;
}

.primary-path {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

.extra-tags {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin-top: 5px;
}

.extra-tag {
  display: inline-block;
  padding: 2px 6px;
  border-radius: 5px;
  background: rgba(var(--v-theme-on-surface), 0.05);
  color: rgba(var(--v-theme-on-surface), 0.72);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 10.5px;
  overflow-wrap: anywhere;
}

.reason-cell {
  min-width: 180px;
  color: rgba(var(--v-theme-on-surface), 0.76);
}

.empty-box {
  display: flex;
  min-height: 110px;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: rgba(var(--v-theme-on-surface), 0.58);
  font-size: 12.5px;
}

.truncated-note {
  margin-top: 10px;
  color: rgba(var(--v-theme-on-surface), 0.58);
  font-size: 11.5px;
}
</style>
