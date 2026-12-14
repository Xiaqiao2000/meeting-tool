<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useId, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    width?: string
    dismissible?: boolean
    screenScale?: boolean
    dialogClass?: string
  }>(),
  {
    width: '520px',
    dismissible: true,
    screenScale: false,
    dialogClass: ''
  }
)

const emit = defineEmits<{
  (e: 'close'): void
}>()

const titleId = useId()
const dialogRef = ref<HTMLDialogElement | null>(null)
let pressedOutside = false

const dialogStyle = computed(() => {
  if (props.screenScale) {
    const match = props.width.trim().match(/^(\d+(?:\.\d+)?)px$/)
    if (match) {
      const basePx = Number(match[1])
      const ratio = basePx / 560
      const minPx = Math.round(basePx)
      const vw = Number((54 * ratio).toFixed(2))
      const maxPx = Math.round(1680 * ratio)
      return {
        width: `min(calc(100vw - 32px), clamp(${minPx}px, ${vw}vw, ${maxPx}px))`
      }
    }
    return {
      width: 'min(calc(100vw - 32px), clamp(560px, 54vw, 1680px))'
    }
  }
  return {
    width: `min(calc(100vw - 32px), calc(${props.width} * var(--ui-scale, 1)))`
  }
})

function syncOpen(val: boolean) {
  const el = dialogRef.value
  if (!el) return
  if (val && !el.open) {
    if (el.isConnected) {
      el.showModal()
    }
  } else if (!val && el.open) {
    el.close()
  }
}

watch(
  () => props.open,
  (val) => {
    syncOpen(val)
  }
)

onMounted(() => {
  syncOpen(props.open)
})

function onNativeClose() {
  if (dialogRef.value) {
    dialogRef.value.returnValue = ''
  }
  if (props.open) {
    if (!props.dismissible) {
      void nextTick(() => {
        if (props.open) {
          syncOpen(true)
        }
      })
      return
    }
    emit('close')
    void nextTick(() => {
      if (props.open) {
        syncOpen(true)
      }
    })
  }
}

function onEscapeKey(e: KeyboardEvent) {
  if (!props.dismissible) {
    e.preventDefault()
  }
}

function isOutside(e: PointerEvent, el: HTMLDialogElement): boolean {
  if (e.target !== el) return false
  const r = el.getBoundingClientRect()
  return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom
}

function onPointerDown(e: PointerEvent) {
  if (!dialogRef.value) return
  pressedOutside = isOutside(e, dialogRef.value)
}

function onPointerUp(e: PointerEvent) {
  if (!dialogRef.value) return
  if (props.dismissible && pressedOutside && isOutside(e, dialogRef.value)) {
    dialogRef.value.close()
  }
  pressedOutside = false
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="native-dialog"
    :class="[{ 'modal-screen-scale': screenScale }, dialogClass]"
    :style="dialogStyle"
    :aria-labelledby="titleId"
    v-bind="{ closedby: dismissible ? 'any' : 'none' } as any"
    @cancel="!dismissible && $event.preventDefault()"
    @keydown.esc.stop="onEscapeKey"
    @close="onNativeClose"
    @pointerdown="onPointerDown"
    @pointerup="onPointerUp"
  >
    <div class="modal-hd">
      <h2 :id="titleId" class="t-h3" style="margin: 0">{{ title }}</h2>
      <button
        type="button"
        class="btn btn-text modal-close"
        aria-label="关闭弹窗"
        :disabled="!dismissible"
        @click="dismissible && dialogRef?.close()"
      >
        ✕
      </button>
    </div>
    <div class="modal-bd">
      <slot />
    </div>
    <div v-if="$slots.footer" class="modal-ft">
      <slot name="footer" />
    </div>
  </dialog>
</template>

<style scoped>
/* OPS 投屏场景专属弹窗自适应体系（独立于 .screen-viewport，不影响普通页弹窗）：
   正文/表单/按钮基准：1440px≈17px, 1920px≈22px, 2560px≈28px, 3840px≈38px
   标题基准：1440px≈20.5px, 1920px≈26px, 2560px≈34px, 3840px≈46px */
dialog.native-dialog.modal-screen-scale {
  --fs-h2: clamp(1.25rem, 0.22rem + 1.32vw, 3.125rem);
  --fs-h3: clamp(1.125rem, 0.2rem + 1.2vw, 2.875rem);
  --fs-body: clamp(0.9375rem, 0.15rem + 1.01vw, 2.375rem);
  --fs-sm: clamp(0.875rem, 0.14rem + 0.88vw, 2.125rem);
  --fs-xs: clamp(0.8125rem, 0.14rem + 0.78vw, 1.875rem);

  --ctl-xs: clamp(1.5rem, 0.3rem + 1.15vw, 2.75rem);
  --ctl-sm: clamp(1.875rem, 0.4rem + 1.48vw, 3.5rem);
  --ctl-md: clamp(2.25rem, 0.45rem + 1.85vw, 4.375rem);
  --ctl-lg: clamp(2.625rem, 0.55rem + 2.15vw, 5rem);

  --sp-1: clamp(4px, 0.28vw, 10px);
  --sp-2: clamp(8px, 0.52vw, 18px);
  --sp-3: clamp(12px, 0.78vw, 26px);
  --sp-4: clamp(16px, 1.05vw, 34px);
  --sp-5: clamp(20px, 1.3vw, 42px);
  --sp-6: clamp(24px, 1.55vw, 48px);

  font-size: var(--fs-body);
  max-width: calc(100vw - 32px);
  max-height: calc(100vh - 32px);
  max-height: calc(100dvh - 32px);
  overflow: hidden;
}

dialog.native-dialog.modal-screen-scale .modal-hd {
  flex: 0 0 auto;
  padding: var(--sp-4) var(--sp-5);
  gap: var(--sp-3);
}

dialog.native-dialog.modal-screen-scale .modal-hd h2 {
  font-size: var(--fs-h3);
  line-height: 1.3;
  min-width: 0;
  overflow-wrap: anywhere;
}

dialog.native-dialog.modal-screen-scale .modal-bd {
  flex: 1 1 auto;
  min-height: 0;
  max-height: none;
  padding: var(--sp-5);
  overflow-y: auto;
  overscroll-behavior: contain;
}

dialog.native-dialog.modal-screen-scale .modal-ft {
  flex: 0 0 auto;
  flex-wrap: wrap;
  padding: var(--sp-3) var(--sp-5);
  gap: var(--sp-3);
}

dialog.native-dialog.modal-screen-scale :deep(.form-item) {
  min-width: 0;
  margin-bottom: var(--sp-4);
}

dialog.native-dialog.modal-screen-scale :deep(.form-label),
dialog.native-dialog.modal-screen-scale :deep(.field label) {
  font-size: var(--fs-sm);
  margin-bottom: var(--sp-2);
  line-height: 1.35;
}

dialog.native-dialog.modal-screen-scale :deep(.input),
dialog.native-dialog.modal-screen-scale :deep(.select) {
  min-height: var(--ctl-md);
  height: auto;
  padding: 0.24em var(--sp-3);
  font-size: var(--fs-body);
  line-height: 1.35;
}

dialog.native-dialog.modal-screen-scale :deep(.textarea) {
  min-height: clamp(72px, 3.6em, 200px);
  max-height: clamp(180px, 32dvh, 460px);
  height: auto;
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-body);
  line-height: 1.5;
}

dialog.native-dialog.modal-screen-scale :deep(.btn) {
  min-height: var(--ctl-md);
  height: auto;
  padding: 0.25em var(--sp-4);
  font-size: var(--fs-body);
  line-height: 1.25;
}

dialog.native-dialog.modal-screen-scale :deep(.btn-sm) {
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.18em var(--sp-3);
  font-size: var(--fs-xs);
  line-height: 1.25;
}

dialog.native-dialog.modal-screen-scale :deep(.form-error),
dialog.native-dialog.modal-screen-scale :deep(.form-tip) {
  font-size: var(--fs-xs);
  margin-top: var(--sp-1);
  line-height: 1.4;
}

dialog.native-dialog.modal-screen-scale .modal-close {
  flex-shrink: 0;
  min-height: var(--ctl-sm);
  min-width: var(--ctl-sm);
  padding: 0.12em 0.35em;
  font-size: calc(var(--fs-h2) * 0.9);
  line-height: 1;
}
</style>
