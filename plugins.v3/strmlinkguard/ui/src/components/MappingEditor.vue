<script setup>
import { computed } from 'vue'
import { detectMappingIssues } from '../utils.js'

const props = defineProps({
  modelValue: { type: Array, required: true },
  mappingError: { type: String, default: '' },
  storageId: { type: String, default: '' },
  busyKey: { type: String, default: '' },
  supportsFolderPicker: { type: Boolean, default: false },
})

const emit = defineEmits(['update:modelValue', 'choose-directory', 'restore-defaults'])

const issues = computed(() => detectMappingIssues(props.modelValue))

function updateField(index, field, value) {
  const next = props.modelValue.map((item, idx) => (idx === index ? { ...item, [field]: value } : item))
  emit('update:modelValue', next)
}

function addMapping() {
  const next = [
    ...props.modelValue,
    { name: `映射 ${props.modelValue.length + 1}`, local: '', remote: '' },
  ]
  emit('update:modelValue', next)
}

function removeMapping(index) {
  if (props.modelValue.length <= 1) return
  emit('update:modelValue', props.modelValue.filter((_, idx) => idx !== index))
}
</script>

<template>
  <section id="section-mappings" class="section-card">
    <div class="section-heading">
      <div class="section-icon">02</div>
      <div class="section-title-group">
        <div class="title-row">
          <h3>本地 ↔ 115 目录映射</h3>
          <v-chip size="x-small" color="primary" variant="tonal">{{ modelValue.length }} 组</v-chip>
        </div>
        <p>每组按相对路径一一核对；多媒体库场景可添加多组独立映射。</p>
      </div>
      <v-spacer />
      <div class="heading-actions">
        <v-btn size="small" variant="text" prepend-icon="mdi-restore" @click="emit('restore-defaults')">恢复默认</v-btn>
        <v-btn size="small" prepend-icon="mdi-plus" variant="tonal" color="primary" @click="addMapping">添加目录组</v-btn>
      </div>
    </div>

    <v-alert v-if="mappingError" class="section-alert" type="warning" variant="tonal" density="compact">
      {{ mappingError }}
      <template #append>
        <v-btn size="small" variant="text" @click="emit('restore-defaults')">恢复默认映射</v-btn>
      </template>
    </v-alert>

    <v-alert
      v-for="(warning, idx) in issues.globalWarnings"
      :key="idx"
      class="section-alert"
      type="warning"
      variant="tonal"
      density="compact"
    >
      {{ warning }}
    </v-alert>

    <div class="mapping-list">
      <article
        v-for="(mapping, index) in modelValue"
        :key="index"
        class="mapping-card"
        :class="{ 'mapping-card-warn': Boolean(issues.byIndex[index]?.length) }"
      >
        <div class="mapping-title-row">
          <span class="mapping-index">#{{ String(index + 1).padStart(2, '0') }}</span>
          <v-text-field
            :model-value="mapping.name"
            class="mapping-name"
            label="映射名称"
            placeholder="例如：电影库"
            variant="underlined"
            density="compact"
            hide-details
            @update:model-value="updateField(index, 'name', $event)"
          />
          <v-chip
            v-if="issues.byIndex[index]?.length"
            size="x-small"
            color="warning"
            variant="tonal"
          >
            {{ issues.byIndex[index][0] }}
          </v-chip>
          <v-chip
            v-else
            size="x-small"
            color="success"
            variant="tonal"
          >
            已配对
          </v-chip>
          <v-btn
            icon="mdi-delete-outline"
            size="small"
            variant="text"
            aria-label="移除映射"
            :disabled="modelValue.length <= 1"
            @click="removeMapping(index)"
          />
        </div>

        <div class="directory-grid">
          <div class="directory-box local-box">
            <div class="directory-box-head">
              <span class="directory-label"><v-icon size="15">mdi-harddisk</v-icon>本地 STRM 目录</span>
              <span class="storage-tag">local</span>
            </div>
            <div class="directory-input-row">
              <v-text-field
                :model-value="mapping.local"
                label="本地目录路径"
                placeholder="例如 /strm"
                variant="outlined"
                density="compact"
                hide-details
                @update:model-value="updateField(index, 'local', $event)"
              />
              <v-btn
                class="picker-btn"
                variant="tonal"
                prepend-icon="mdi-folder-open-outline"
                :loading="busyKey === index + ':local'"
                :disabled="Boolean(busyKey)"
                @click="emit('choose-directory', { index, side: 'local' })"
              >
                选择目录
              </v-btn>
            </div>
            <div class="directory-hint">
              {{ supportsFolderPicker ? '调用 MoviePilot 本地目录选择器' : '当前前端无原生选择器，请手动填写路径' }}
            </div>
          </div>

          <div class="mapping-connector" aria-hidden="true">
            <v-icon size="18">mdi-swap-horizontal</v-icon>
          </div>

          <div class="directory-box remote-box">
            <div class="directory-box-head">
              <span class="directory-label"><v-icon size="15">mdi-cloud-outline</v-icon>115 网盘媒体库目录</span>
              <span class="storage-tag">{{ storageId || '未选实例' }}</span>
            </div>
            <div class="directory-input-row">
              <v-text-field
                :model-value="mapping.remote"
                label="115 目录路径"
                placeholder="例如 /媒体库"
                variant="outlined"
                density="compact"
                hide-details
                @update:model-value="updateField(index, 'remote', $event)"
              />
              <v-btn
                class="picker-btn"
                variant="tonal"
                color="primary"
                prepend-icon="mdi-folder-open-outline"
                :loading="busyKey === index + ':remote'"
                :disabled="Boolean(busyKey) || !storageId"
                @click="emit('choose-directory', { index, side: 'remote' })"
              >
                选择目录
              </v-btn>
            </div>
            <div class="directory-hint">
              {{ storageId ? '选择结果会严格校验属于当前 115 实例' : '请先在上方选择 115 存储实例' }}
            </div>
          </div>
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped>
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

.title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 2px;
}

.section-title-group h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
}

.section-title-group p {
  margin: 0;
  color: rgba(var(--v-theme-on-surface), 0.64);
  font-size: 12.5px;
  line-height: 1.5;
}

.heading-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.section-alert {
  margin-bottom: 12px;
}

.mapping-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.mapping-card {
  min-width: 0;
  padding: 14px;
  border: 1px solid rgba(var(--v-border-color), 0.72);
  border-radius: 12px;
  background: rgba(var(--v-theme-surface-variant), 0.16);
  transition: border-color 0.18s ease;
}

.mapping-card-warn {
  border-color: rgba(var(--v-theme-warning), 0.65);
}

.mapping-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}

.mapping-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 2px 8px;
  border-radius: 999px;
  color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.11);
  font-size: 11px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.mapping-name {
  max-width: 280px;
  flex: 1 1 180px;
}

.directory-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 28px minmax(0, 1fr);
  align-items: center;
  gap: 10px;
}

.directory-box {
  min-width: 0;
  padding: 12px;
  border: 1px solid rgba(var(--v-border-color), 0.58);
  border-radius: 10px;
  background: rgba(var(--v-theme-surface), 0.66);
}

.directory-box-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 9px;
}

.directory-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 650;
}

.local-box .directory-label {
  color: rgb(var(--v-theme-secondary));
}

.remote-box .directory-label {
  color: rgb(var(--v-theme-primary));
}

.storage-tag {
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 1px 7px;
  border-radius: 999px;
  background: rgba(var(--v-theme-on-surface), 0.07);
  color: rgba(var(--v-theme-on-surface), 0.62);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 10.5px;
}

.directory-input-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.directory-input-row .v-input {
  min-width: 0;
  flex: 1 1 auto;
}

.picker-btn {
  min-height: 40px;
  flex: 0 0 auto;
  padding-inline: 11px;
  font-size: 12px;
}

.directory-hint {
  margin-top: 7px;
  color: rgba(var(--v-theme-on-surface), 0.54);
  font-size: 11px;
}

.mapping-connector {
  display: grid;
  place-items: center;
  color: rgba(var(--v-theme-on-surface), 0.45);
}

@media (max-width: 780px) {
  .section-heading {
    flex-wrap: wrap;
  }
  .section-heading .v-spacer {
    display: none;
  }
  .heading-actions {
    width: 100%;
    padding-left: 46px;
  }
  .directory-grid {
    grid-template-columns: minmax(0, 1fr);
    gap: 8px;
  }
  .mapping-connector {
    height: 18px;
    transform: rotate(90deg);
  }
  .directory-input-row {
    flex-direction: column;
    align-items: stretch;
  }
  .picker-btn {
    width: 100%;
  }
}
</style>
