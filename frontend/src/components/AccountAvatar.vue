<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import AppModal from '@/components/AppModal.vue'
import { appBasePath } from '@/utils/basePath'

const props = defineProps<{ userId: string }>()
const avatars = ['橘猫', '北极熊', '柴犬', '小兔', '熊猫', '水豚', '企鹅', '小熊猫', '卷毛狗']
const storageKey = `omt:avatar:${appBasePath()}:${props.userId}`

function readAvatar() {
  try {
    const saved = localStorage.getItem(storageKey)
    if (saved !== null && /^[0-8]$/.test(saved)) return Number(saved)
  } catch {
    // Browsers can block storage. Keep the same account-based default.
  }
  let tile = 0
  for (const char of props.userId) {
    tile = (tile * 31 + char.charCodeAt(0)) % avatars.length
  }
  return tile
}

function position(tile: number) {
  return `${(tile % 3) * 50}% ${Math.floor(tile / 3) * 50}%`
}

const current = ref(readAvatar())
const selected = ref(current.value)
const open = ref(false)
const saveFailed = ref(false)

function openPicker() {
  selected.value = current.value
  saveFailed.value = false
  open.value = true
}

function save() {
  try {
    localStorage.setItem(storageKey, String(selected.value))
  } catch {
    saveFailed.value = true
    return
  }
  current.value = selected.value
  open.value = false
}

function syncAvatar(event: StorageEvent) {
  if (event.key === storageKey || event.key === null) current.value = readAvatar()
}

onMounted(() => window.addEventListener('storage', syncAvatar))
onBeforeUnmount(() => window.removeEventListener('storage', syncAvatar))
</script>

<template>
  <button
    type="button"
    class="avatar avatar-trigger"
    :style="{ backgroundPosition: position(current) }"
    title="更换头像"
    :aria-label="`更换头像，当前为${avatars[current]}`"
    aria-haspopup="dialog"
    :aria-expanded="open"
    @click="openPicker"
  ></button>
  <AppModal :open="open" title="选择头像" width="376px" @close="open = false">
    <div class="avatar-grid" role="radiogroup" aria-label="可选头像">
      <input
        v-for="(name, index) in avatars"
        :key="name"
        v-model="selected"
        type="radio"
        name="account-avatar"
        class="avatar"
        :value="index"
        :aria-label="name"
        :title="name"
        :autofocus="index === current"
        :style="{ backgroundPosition: position(index) }"
      />
    </div>
    <p v-if="saveFailed" class="form-error show" role="alert">头像未保存，请检查浏览器存储权限。</p>
    <template #footer>
      <button type="button" class="btn" @click="open = false">取消</button>
      <button type="button" class="btn btn-primary" @click="save">保存</button>
    </template>
  </AppModal>
</template>

<style scoped>
.avatar {
  appearance: none;
  border: 0;
  padding: 0;
  cursor: pointer;
}
.avatar:hover {
  box-shadow: 0 0 0 3px var(--primary-border);
}
.avatar:focus-visible {
  outline: 2px solid var(--primary-active);
  outline-offset: 4px;
}
.avatar-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  justify-items: center;
  gap: var(--sp-6) var(--sp-4);
  padding: var(--sp-2) 0;
}
.avatar-grid .avatar {
  position: relative;
  width: min(80%, 96px);
}
@supports not (aspect-ratio: 1) {
  .avatar-trigger {
    height: clamp(36px, 2rem + 0.25vw, 40px);
  }
  .avatar-grid .avatar {
    width: min(18vw, 80px);
    height: min(18vw, 80px);
  }
}
.avatar-grid .avatar:checked {
  box-shadow: 0 0 0 3px var(--bg-card), 0 0 0 6px var(--primary);
}
.avatar-grid .avatar:checked::after {
  content: '✓';
  position: absolute;
  right: -3px;
  bottom: -3px;
  width: 22px;
  line-height: 22px;
  text-align: center;
  font-weight: 700;
  border: 2px solid var(--bg-card);
  border-radius: 50%;
  color: var(--bg-card);
  background: var(--primary-active);
}
</style>
