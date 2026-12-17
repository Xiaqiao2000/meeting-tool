<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  rate: number | null | undefined
  width?: string
}>()

const clamped = computed(() => {
  if (props.rate === null || props.rate === undefined || Number.isNaN(props.rate)) return null
  return Math.max(0, Math.min(100, Math.round(props.rate)))
})
</script>

<template>
  <span v-if="clamped === null" class="t-3">—</span>
  <span v-else class="pbar-wrap">
    <span
      class="pbar-track"
      :style="{
        width: width ? `max(${width}, 3.6em)` : '4.5em'
      }"
    >
      <span class="pbar-fill" :style="{ width: `${clamped}%` }" />
    </span>
    <span class="t-num t-sm">{{ clamped }}%</span>
  </span>
</template>

<style scoped>
.pbar-wrap {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  gap: 0.5em;
}
.pbar-wrap .t-num {
  flex: none;
}
.pbar-track {
  display: inline-block;
  height: clamp(6px, 0.42em, 16px);
  border-radius: 999px;
  background: var(--fill-muted);
  vertical-align: middle;
  overflow: hidden;
  min-width: 0;
}
.pbar-fill {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: var(--primary);
}
</style>
