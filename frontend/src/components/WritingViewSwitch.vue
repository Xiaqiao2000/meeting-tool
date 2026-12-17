<script setup lang="ts">
defineProps<{ modelValue: boolean; disabled?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [editing: boolean] }>()
</script>

<template>
  <div class="writing-switch" role="group" aria-label="正文视图">
    <button type="button" :aria-pressed="!modelValue" :disabled="disabled" @click="emit('update:modelValue', false)">
      正文概览
    </button>
    <button type="button" :aria-pressed="modelValue" :disabled="disabled" @click="emit('update:modelValue', true)">
      编辑正文
    </button>
  </div>
</template>

<style scoped>
.writing-switch {
  display: inline-flex;
  padding: 2px;
  gap: 2px;
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
}
.writing-switch button {
  padding: 4px 10px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: var(--fs-sm);
  line-height: 1.4;
  cursor: pointer;
  white-space: nowrap;
}
.writing-switch button[aria-pressed="true"] {
  background: var(--bg-card);
  box-shadow: 0 1px 3px rgb(20 50 90 / 14%);
  font-weight: 600;
  color: var(--primary-active);
}
.writing-switch button:hover:not(:disabled) { color: var(--primary); }
.writing-switch button:disabled { cursor: wait; opacity: .7; }
</style>
