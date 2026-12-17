<script setup lang="ts">
import { computed, onMounted, watch } from 'vue'
import { useAppStore } from '@/stores/app'
import { useModelPreferences } from '@/utils/modelPreferences'

const props = withDefaults(defineProps<{
  modelValue: string
  disabled?: boolean
  localLabel?: string
}>(), { localLabel: '按记录整理' })
const emit = defineEmits<{ 'update:modelValue': [id: string] }>()
const store = useAppStore()
const {
  config, loading, saving, load, setPreferred, effectiveModelId, isUnavailable, isFallbackFromUnavailable, modelLabel
} = useModelPreferences()
const active = computed(() => effectiveModelId(props.modelValue))
const unavailable = computed(() => isUnavailable(props.modelValue))
const fellBack = computed(() => isFallbackFromUnavailable(props.modelValue))
const starred = computed(() => active.value === config.value?.personal_id && !unavailable.value && !fellBack.value)
const starTitle = computed(() => starred.value ? '当前为我的默认模型，点击改为跟随全站默认' : '将当前模型设为我的默认')
const defaultLabel = computed(() => {
  if (isUnavailable()) return '默认模型不可用'
  return effectiveModelId() === 'local' ? props.localLabel : modelLabel()
})

function choose(event: Event) {
  emit('update:modelValue', (event.target as HTMLSelectElement).value)
}

async function toggleStar() {
  if (!config.value || saving.value || props.disabled || unavailable.value) return
  const id = starred.value ? '' : active.value
  if (!await setPreferred(id)) void load(true)
}

watch([() => store.state.user?.id, () => store.state.user?.role, () => store.state.user?.active], () => {
  emit('update:modelValue', '')
  void load()
})
onMounted(() => void load())
</script>

<template>
  <div class="model-picker" :class="{ unavailable }">
    <template v-if="config">
      <div class="picker-controls">
        <select
          :value="modelValue" class="select" aria-label="选择模型"
          :disabled="disabled || saving" :title="modelLabel(modelValue)"
          @change="choose" @focus="!loading && load(true)"
        >
          <option value="">{{ defaultLabel }} · 默认</option>
          <option v-if="modelValue && unavailable" :value="modelValue" disabled>模型已停用</option>
          <option v-for="item in config.models" :key="item.id" :value="item.id" :title="item.description">
            {{ item.label }}
          </option>
          <option v-if="config.models.length || modelValue === 'local' || unavailable" value="local">
            {{ localLabel }}
          </option>
        </select>
        <button
          type="button" class="default-btn" :class="{ 'is-default': starred }" :aria-pressed="starred"
          :aria-label="starTitle" :title="starTitle" :disabled="disabled || unavailable || saving"
          @click="toggleStar"
        >
          <svg viewBox="0 0 24 24" width="13" height="13" aria-hidden="true" stroke="currentColor"
            stroke-width="1.8" stroke-linejoin="round" :fill="starred ? 'currentColor' : 'none'">
            <path d="m12 3 2.8 5.7 6.3.9-4.55 4.46 1.08 6.27L12 17.37l-5.63 2.96 1.08-6.27L2.9 9.6l6.3-.9Z" />
          </svg>
          <span>{{ starred ? '已为默认' : '设为默认' }}</span>
        </button>
      </div>
      <span v-if="fellBack" class="picker-fallback" role="status">
        原默认已停用，已自动改用全站默认
        <button class="btn btn-sm btn-text" type="button" :disabled="disabled || saving" @click="setPreferred('')">
          确认跟随
        </button>
      </span>
      <span v-else-if="unavailable" class="picker-warning" role="status">
        所选模型已停用
        <button v-if="!modelValue" class="btn btn-sm" type="button" :disabled="disabled || saving" @click="setPreferred('')">
          改用全站默认
        </button>
      </span>
    </template>
    <span v-else-if="loading" class="t-xs t-2" role="status">正在读取模型…</span>
    <button v-else type="button" class="btn btn-sm" :disabled="disabled" @click="load(true)">
      重新读取模型
    </button>
  </div>
</template>

<style scoped>
.model-picker, .picker-controls, .picker-warning {
  display: inline-flex;
  align-items: center;
  min-width: 0;
  max-width: 100%;
  font-size: var(--fs-xs);
}
.model-picker, .picker-warning { flex-wrap: wrap; gap: 5px; }
.picker-controls {
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  color: var(--text-1);
}
.picker-controls:focus-within { border-color: var(--primary); }
.model-picker .select {
  width: auto;
  max-width: 16em;
  min-width: 0;
  min-height: var(--ctl-sm);
  height: var(--ctl-sm);
  padding: 0 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  border: 0;
  font-size: inherit;
  font-weight: 500;
}
.default-btn {
  background: none;
  border: 0;
  border-left: 1px solid var(--border-2);
  color: var(--text-2);
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 0 7px;
  min-height: var(--ctl-sm);
  font-size: var(--fs-xs);
  white-space: nowrap;
  flex-shrink: 0;
  cursor: pointer;
}
.default-btn.is-default, .default-btn:hover:not(:disabled) { color: var(--primary-active); }
.default-btn:disabled { cursor: not-allowed; opacity: .55; }
.picker-warning { color: var(--warning-text); }
.picker-fallback {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--text-2);
}
.unavailable .picker-controls { border-color: var(--warning-border); }
</style>
