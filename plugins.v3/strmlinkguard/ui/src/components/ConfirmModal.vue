<script setup>
import { onMounted, onUnmounted } from 'vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  title: { type: String, default: '确认操作' },
  description: { type: String, default: '' },
  highlights: { type: Array, default: () => [] },
  confirmText: { type: String, default: '确认执行' },
  cancelText: { type: String, default: '取消' },
  tone: { type: String, default: 'error' },
  loading: { type: Boolean, default: false },
})

const emit = defineEmits(['confirm', 'cancel'])

function handleKeydown(event) {
  if (props.open && event.key === 'Escape' && !props.loading) {
    emit('cancel')
  }
}

onMounted(() => window.addEventListener('keydown', handleKeydown))
onUnmounted(() => window.removeEventListener('keydown', handleKeydown))
</script>

<template>
  <div v-if="open" class="confirm-backdrop" role="dialog" aria-modal="true" @click.self="!loading && emit('cancel')">
    <div class="confirm-card">
      <div class="confirm-header">
        <div class="confirm-badge" :class="'tone-' + tone">
          <v-icon size="20">{{ tone === 'error' ? 'mdi-alert-circle-outline' : 'mdi-shield-alert-outline' }}</v-icon>
        </div>
        <div class="confirm-title-wrap">
          <h4>{{ title }}</h4>
          <p v-if="description">{{ description }}</p>
        </div>
      </div>

      <ul v-if="highlights.length" class="confirm-list">
        <li v-for="(item, idx) in highlights" :key="idx">{{ item }}</li>
      </ul>

      <div class="confirm-actions">
        <v-btn variant="text" :disabled="loading" @click="emit('cancel')">{{ cancelText }}</v-btn>
        <v-btn :color="tone" variant="flat" :loading="loading" @click="emit('confirm')">{{ confirmText }}</v-btn>
      </div>
    </div>
  </div>
</template>

<style scoped>
.confirm-backdrop {
  position: fixed;
  inset: 0;
  z-index: 2400;
  display: grid;
  place-items: center;
  padding: 16px;
  background: rgba(15, 23, 42, 0.56);
  backdrop-filter: blur(4px);
}

.confirm-card {
  width: min(460px, 100%);
  padding: 20px;
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  border-radius: 16px;
  background: rgb(var(--v-theme-surface));
  color: rgb(var(--v-theme-on-surface));
  box-shadow: 0 20px 48px rgba(0, 0, 0, 0.28);
}

.confirm-header {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}

.confirm-badge {
  display: grid;
  width: 38px;
  height: 38px;
  flex: 0 0 38px;
  place-items: center;
  border-radius: 11px;
}

.confirm-badge.tone-error {
  color: rgb(var(--v-theme-error));
  background: rgba(var(--v-theme-error), 0.14);
}

.confirm-badge.tone-warning {
  color: rgb(var(--v-theme-warning));
  background: rgba(var(--v-theme-warning), 0.14);
}

.confirm-title-wrap h4 {
  margin: 0 0 4px;
  font-size: 16px;
  font-weight: 650;
}

.confirm-title-wrap p {
  margin: 0;
  color: rgba(var(--v-theme-on-surface), 0.72);
  font-size: 13px;
  line-height: 1.55;
}

.confirm-list {
  margin: 14px 0 0;
  padding: 11px 14px 11px 28px;
  border-radius: 10px;
  background: rgba(var(--v-theme-surface-variant), 0.24);
  color: rgba(var(--v-theme-on-surface), 0.78);
  font-size: 12px;
  line-height: 1.6;
}

.confirm-list li + li {
  margin-top: 4px;
}

.confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 18px;
}
</style>
