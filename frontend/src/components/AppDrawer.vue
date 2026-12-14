<script setup lang="ts">
import { onBeforeUnmount, onMounted, useId, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    width?: string
  }>(),
  {
    width: '640px'
  }
)

const emit = defineEmits<{
  (e: 'close'): void
}>()

const titleId = useId()

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && props.open) {
    if (e.defaultPrevented || document.querySelector('dialog[open]')) return
    emit('close')
  }
}

watch(
  () => props.open,
  (val) => {
    if (val) window.addEventListener('keydown', onKeydown)
    else window.removeEventListener('keydown', onKeydown)
  }
)

onMounted(() => {
  if (props.open) window.addEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div class="mask" :class="{ show: open }" @click="emit('close')" />
    <aside
      class="drawer"
      :class="{ show: open }"
      :style="{ width: `min(100vw, calc(${width} * var(--ui-scale, 1)))` }"
      :aria-labelledby="titleId"
      :aria-hidden="!open"
    >
      <div class="drawer-hd">
        <span :id="titleId">{{ title }}</span>
        <button type="button" class="btn btn-text modal-close" aria-label="关闭抽屉" @click="emit('close')">
          ✕
        </button>
      </div>
      <div class="drawer-bd">
        <slot />
      </div>
      <div v-if="$slots.footer" class="modal-ft">
        <slot name="footer" />
      </div>
    </aside>
  </Teleport>
</template>
