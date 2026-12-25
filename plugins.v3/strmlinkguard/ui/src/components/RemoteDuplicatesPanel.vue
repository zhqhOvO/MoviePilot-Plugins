<script setup>
import { computed, ref } from 'vue'
import { formatFileSize, formatRemoteModifiedTime, getNewestCandidateIdentity } from '../utils.js'

const props = defineProps({
  groups: { type: Array, default: () => [] },
  truncated: { type: Boolean, default: false },
  running: { type: Boolean, default: false },
  busyKey: { type: String, default: '' },
})

const emit = defineEmits(['request-delete'])

const selections = ref({})

const newestByGroup = computed(() => {
  const map = {}
  for (const group of props.groups) {
    map[group.group_id] = getNewestCandidateIdentity(group.candidates || [])
  }
  return map
})

function selectedIds(group) {
  const validIds = new Set((group.candidates || []).map((c) => String(c.fileid || '')).filter(Boolean))
  return (selections.value[group.group_id] || []).filter((id) => validIds.has(id))
}

function isSelected(group, candidate) {
  const id = String(candidate?.fileid || '')
  return Boolean(id) && selectedIds(group).includes(id)
}

function toggleCandidate(group, candidate) {
  if (props.running || Boolean(props.busyKey) || !group.can_delete || !candidate?.fileid) return
  const id = String(candidate.fileid)
  const current = new Set(selectedIds(group))
  if (current.has(id)) current.delete(id)
  else current.add(id)
  selections.value = { ...selections.value, [group.group_id]: [...current] }
}

function selectOlderKeepNewest(group) {
  const meta = newestByGroup.value[group.group_id]
  if (!meta?.newestFileid || !group.can_delete) return
  const olderIds = (group.candidates || [])
    .map((c) => String(c.fileid || '').trim())
    .filter((id) => id && id !== meta.newestFileid)
  selections.value = { ...selections.value, [group.group_id]: olderIds }
}

function clearGroupSelection(group) {
  selections.value = { ...selections.value, [group.group_id]: [] }
}

function canSubmitGroup(group) {
  const count = selectedIds(group).length
  const total = (group.candidates || []).length
  return !props.running && !props.busyKey && group.can_delete && count > 0 && count < total
}
</script>

<template>
  <section v-if="groups.length" class="panel duplicates-panel">
    <div class="section-heading">
      <div>
        <h3>远端同名重复文件</h3>
        <p>逐组勾选确认要删除的远端文件，每组强制至少保留 1 个文件；执行前会再次核验 fileid 与修改时间。</p>
      </div>
      <v-chip size="small" color="warning" variant="tonal">{{ groups.length }} 组待处理</v-chip>
    </div>

    <v-alert type="warning" variant="tonal" density="compact" prepend-icon="mdi-shield-alert-outline">
      手动删除需在设置中同时开启“允许执行真实删除”与“允许删除远端重复文件”。仅删除勾选的 fileid；若远端文件发生变化或目录不完整会自动跳过并保留。
    </v-alert>

    <div class="group-list">
      <article v-for="group in groups" :key="group.group_id" class="duplicate-group">
        <div class="group-header">
          <div class="group-title-block">
            <div class="group-name-row">
              <strong>{{ group.name || '同名媒体文件' }}</strong>
              <v-chip size="x-small" color="primary" variant="tonal">{{ group.mapping_name }}</v-chip>
              <v-chip size="x-small" variant="tonal">{{ (group.candidates || []).length }} 个候选</v-chip>
            </div>
            <div class="group-meta">
              <span>远端目录：<code>{{ group.remote_directory }}</code></span>
              <span>本地 STRM：<code>{{ group.relative_strm }}</code></span>
            </div>
          </div>

          <div v-if="group.can_delete" class="group-quick-actions">
            <v-btn
              v-if="newestByGroup[group.group_id]?.newestFileid"
              size="x-small"
              variant="tonal"
              color="primary"
              :disabled="running || Boolean(busyKey)"
              @click="selectOlderKeepNewest(group)"
            >
              保留最新（勾选旧文件）
            </v-btn>
            <v-btn
              v-if="selectedIds(group).length"
              size="x-small"
              variant="text"
              :disabled="running || Boolean(busyKey)"
              @click="clearGroupSelection(group)"
            >
              清空勾选
            </v-btn>
          </div>
        </div>

        <div class="candidate-list">
          <div
            v-for="candidate in group.candidates || []"
            :key="candidate.fileid || candidate.path"
            class="candidate-item"
            :class="{
              'is-selected': isSelected(group, candidate),
              'is-locked': running || Boolean(busyKey) || !group.can_delete || !candidate.fileid,
            }"
            role="checkbox"
            :aria-checked="isSelected(group, candidate)"
            tabindex="0"
            @click="toggleCandidate(group, candidate)"
            @keydown.space.prevent="toggleCandidate(group, candidate)"
            @keydown.enter.prevent="toggleCandidate(group, candidate)"
          >
            <div class="check-box" :class="{ checked: isSelected(group, candidate) }">
              <v-icon v-if="isSelected(group, candidate)" size="14">mdi-check</v-icon>
            </div>

            <div class="candidate-body">
              <div class="candidate-path-row">
                <code>{{ candidate.path }}</code>
                <v-chip
                  v-if="newestByGroup[group.group_id]?.newestFileid === String(candidate.fileid || '')"
                  size="x-small"
                  color="success"
                  variant="tonal"
                >
                  最新
                </v-chip>
              </div>
              <div class="candidate-meta">
                <span>{{ formatRemoteModifiedTime(candidate) }}</span>
                <span>·</span>
                <span>{{ formatFileSize(candidate.size) }}</span>
                <span>·</span>
                <span>fileid: <code>{{ candidate.fileid || '不可用' }}</code></span>
              </div>
            </div>

            <v-chip
              size="x-small"
              :color="isSelected(group, candidate) ? 'error' : 'success'"
              variant="tonal"
            >
              {{ isSelected(group, candidate) ? '待删除' : '保留' }}
            </v-chip>
          </div>
        </div>

        <div class="group-footer">
          <span v-if="!group.can_delete" class="footer-note warn">
            缺少唯一 fileid，无法安全选择删除。
          </span>
          <span v-else-if="selectedIds(group).length >= (group.candidates || []).length" class="footer-note warn">
            不可全选删除，至少需要保留 1 个远端文件。
          </span>
          <span v-else class="footer-note">
            已勾选 {{ selectedIds(group).length }} 个待删除，将保留 {{ (group.candidates || []).length - selectedIds(group).length }} 个。
          </span>
          <v-spacer />
          <v-btn
            color="error"
            variant="tonal"
            size="small"
            prepend-icon="mdi-delete-outline"
            :loading="busyKey === 'remote:' + group.group_id"
            :disabled="!canSubmitGroup(group)"
            @click="emit('request-delete', { group, fileids: selectedIds(group) })"
          >
            删除所选文件
          </v-btn>
        </div>
      </article>
    </div>

    <div v-if="truncated" class="truncated-note">
      重复组较多，当前仅展示前 {{ groups.length }} 组；处理后可重新扫描继续清理。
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

.duplicates-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.section-heading {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}

.section-heading h3 {
  margin: 0 0 3px;
  font-size: 15px;
  font-weight: 650;
}

.section-heading p {
  margin: 0;
  color: rgba(var(--v-theme-on-surface), 0.65);
  font-size: 12.5px;
  line-height: 1.5;
}

.group-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.duplicate-group {
  min-width: 0;
  padding: 14px;
  border: 1px solid rgba(var(--v-border-color), 0.7);
  border-radius: 12px;
  background: rgba(var(--v-theme-surface-variant), 0.14);
}

.group-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}

.group-title-block {
  min-width: 0;
  flex: 1 1 260px;
}

.group-name-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
  margin-bottom: 5px;
}

.group-name-row strong {
  font-size: 13.5px;
  overflow-wrap: anywhere;
}

.group-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  color: rgba(var(--v-theme-on-surface), 0.62);
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

.group-meta code,
.candidate-path-row code,
.candidate-meta code {
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(var(--v-theme-on-surface), 0.07);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 11px;
}

.group-quick-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.candidate-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 12px;
}

.candidate-item {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid rgba(var(--v-border-color), 0.56);
  border-radius: 10px;
  background: rgba(var(--v-theme-surface), 0.62);
  cursor: pointer;
  user-select: none;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.candidate-item:hover:not(.is-locked) {
  border-color: rgba(var(--v-theme-primary), 0.45);
}

.candidate-item.is-selected {
  border-color: rgba(var(--v-theme-error), 0.6);
  background: rgba(var(--v-theme-error), 0.06);
}

.candidate-item.is-locked {
  opacity: 0.6;
  cursor: not-allowed;
}

.check-box {
  display: grid;
  width: 18px;
  height: 18px;
  flex: 0 0 18px;
  place-items: center;
  border: 1.5px solid rgba(var(--v-theme-on-surface), 0.36);
  border-radius: 5px;
  color: #fff;
  transition: all 0.15s ease;
}

.check-box.checked {
  border-color: rgb(var(--v-theme-error));
  background: rgb(var(--v-theme-error));
}

.candidate-body {
  min-width: 0;
  flex: 1 1 auto;
}

.candidate-path-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 4px;
}

.candidate-path-row code {
  overflow-wrap: anywhere;
  font-weight: 600;
}

.candidate-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 6px;
  color: rgba(var(--v-theme-on-surface), 0.62);
  font-size: 11px;
}

.group-footer {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 11px;
  flex-wrap: wrap;
}

.footer-note {
  color: rgba(var(--v-theme-on-surface), 0.64);
  font-size: 12px;
}

.footer-note.warn {
  color: rgb(var(--v-theme-warning));
}

.truncated-note {
  color: rgba(var(--v-theme-on-surface), 0.58);
  font-size: 11.5px;
}

@media (max-width: 640px) {
  .group-footer .v-spacer {
    display: none;
  }
  .group-footer .v-btn {
    width: 100%;
  }
}
</style>
