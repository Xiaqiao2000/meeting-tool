<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

export interface DropdownMenuItem {
  key: string
  label: string
  href?: string
  download?: string | boolean
  target?: string
  danger?: boolean
  primary?: boolean
  active?: boolean
  disabled?: boolean
  dividerBefore?: boolean
  title?: string
  badge?: string
}

const props = withDefaults(
  defineProps<{
    label?: string
    items?: DropdownMenuItem[]
    align?: 'left' | 'right'
    buttonClass?: string
    caret?: boolean
    stealth?: boolean
    title?: string
    disabled?: boolean
  }>(),
  {
    label: '更多操作',
    items: () => [],
    align: 'right',
    buttonClass: 'btn btn-sm',
    caret: true,
    stealth: false,
    title: '',
    disabled: false
  }
)

const emit = defineEmits<{
  (e: 'select', key: string): void
}>()

const open = ref(false)
const hostRef = ref<HTMLElement | null>(null)

function toggle() {
  if (props.disabled) return
  open.value = !open.value
}

function close() {
  open.value = false
}

function onPick(item: DropdownMenuItem) {
  if (item.disabled) return
  close()
  if (!item.href) {
    emit('select', item.key)
  }
}

function onDocClick(ev: MouseEvent) {
  if (!open.value) return
  const host = hostRef.value
  if (host && ev.target instanceof Node && !host.contains(ev.target)) {
    close()
  }
}

function onDocKeydown(ev: KeyboardEvent) {
  if (ev.key === 'Escape' && open.value) {
    close()
  }
}

onMounted(() => {
  document.addEventListener('click', onDocClick, true)
  document.addEventListener('keydown', onDocKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('click', onDocClick, true)
  document.removeEventListener('keydown', onDocKeydown)
})

defineExpose({ close, open })
</script>

<template>
  <div ref="hostRef" class="ad-host" :class="{ 'is-open': open }">
    <button
      type="button"
      class="ad-trigger"
      :class="[stealth ? 'ad-stealth' : buttonClass, { 'is-open': open }]"
      :aria-expanded="open"
      :aria-label="stealth ? (title || label) : undefined"
      aria-haspopup="menu"
      :title="title || (stealth ? label : undefined) || undefined"
      :disabled="disabled"
      @click.stop="toggle"
    >
      <slot name="trigger">
        <template v-if="stealth">
          <span class="ad-stealth-dots" aria-hidden="true">···</span>
        </template>
        <template v-else>
          <span>{{ label }}</span>
          <span v-if="caret" class="ad-caret" :class="{ open }" aria-hidden="true">▾</span>
        </template>
      </slot>
    </button>

    <div
      v-if="open"
      class="ad-menu"
      :class="align === 'left' ? 'is-left' : 'is-right'"
      role="menu"
      @click.stop
    >
      <slot name="header" />
      <template v-for="item in items" :key="item.key">
        <div v-if="item.dividerBefore" class="ad-divider" role="separator" />
        <a
          v-if="item.href"
          :href="item.disabled ? undefined : item.href"
          :download="item.download === true ? '' : item.download || undefined"
          :target="item.target || undefined"
          :rel="item.target === '_blank' ? 'noopener noreferrer' : undefined"
          class="ad-item"
          :class="{
            'is-danger': item.danger,
            'is-primary': item.primary,
            'is-active': item.active,
            'is-disabled': item.disabled
          }"
          :title="item.title || undefined"
          role="menuitem"
          @click="item.disabled ? $event.preventDefault() : close()"
        >
          <span class="ad-item-lbl">{{ item.label }}</span>
          <span v-if="item.badge" class="ad-item-badge t-num">{{ item.badge }}</span>
        </a>
        <button
          v-else
          type="button"
          class="ad-item"
          :class="{
            'is-danger': item.danger,
            'is-primary': item.primary,
            'is-active': item.active,
            'is-disabled': item.disabled
          }"
          :disabled="item.disabled"
          :title="item.title || undefined"
          role="menuitem"
          @click="onPick(item)"
        >
          <span class="ad-item-lbl">{{ item.label }}</span>
          <span v-if="item.badge" class="ad-item-badge t-num">{{ item.badge }}</span>
        </button>
      </template>
      <slot :close="close" />
    </div>
  </div>
</template>

<style scoped>
.ad-host {
  position: relative;
  display: inline-flex;
  align-items: center;
}
.ad-trigger {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}
.ad-stealth {
  min-width: 28px;
  height: 28px;
  padding: 0 7px;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: var(--text-3);
  justify-content: center;
  cursor: pointer;
  opacity: 0.65;
  transition: opacity 0.15s ease, background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}
.ad-stealth:hover:not(:disabled),
.ad-stealth:focus-visible,
.ad-stealth.is-open {
  opacity: 1;
  background: var(--fill-hover, #f1f5f9);
  border-color: var(--border);
  color: var(--text-1);
}
.ad-stealth:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}
.ad-stealth-dots {
  font-size: 16px;
  font-weight: 700;
  line-height: 1;
  letter-spacing: 1px;
}
.ad-caret {
  font-size: 11px;
  opacity: 0.72;
  transition: transform 0.15s ease;
}
.ad-caret.open {
  transform: rotate(180deg);
}
.ad-menu {
  position: absolute;
  top: calc(100% + 5px);
  min-width: 156px;
  max-width: 280px;
  padding: 5px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: var(--bg-card);
  box-shadow: 0 10px 28px rgba(15, 23, 42, 0.14);
  z-index: 60;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.ad-menu.is-right {
  right: 0;
}
.ad-menu.is-left {
  left: 0;
}
.ad-divider {
  height: 1px;
  margin: 4px 6px;
  background: var(--border-2);
}
.ad-item {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 10px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-1);
  font-size: var(--fs-sm);
  font-weight: 400;
  line-height: 1.35;
  text-align: left;
  text-decoration: none;
  cursor: pointer;
  white-space: nowrap;
}
.ad-item:hover:not(.is-disabled) {
  background: var(--fill-hover, #f1f5f9);
  color: var(--text-1);
}
.ad-item.is-active {
  background: var(--primary-bg);
  color: var(--primary-active);
  font-weight: 600;
}
.ad-item.is-primary {
  color: var(--primary-active);
  font-weight: 500;
}
.ad-item.is-danger {
  color: var(--error);
}
.ad-item.is-danger:hover:not(.is-disabled) {
  background: var(--error-bg);
  color: var(--error);
}
.ad-item.is-disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.ad-item-lbl {
  overflow: hidden;
  text-overflow: ellipsis;
}
.ad-item-badge {
  font-size: var(--fs-xs);
  color: var(--text-3);
  flex-shrink: 0;
}
</style>
