<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ApiError, apiRequest } from '@/api/client'
import AppModal from '@/components/AppModal.vue'
import { useAppStore } from '@/stores/app'

interface Policy {
  days: number | null
  keep_from: string
  version: string
}
interface Impact {
  keep_from: string
  count: number
}

const emit = defineEmits<{ (event: 'changed'): void }>()
const store = useAppStore()
const url = '/api/audit/retention'
const presets = [15, 30, 45]
const current = ref<Policy | null>(null)
const choice = ref<number | 'custom' | null>(null)
const custom = ref('')
const opened = ref(false)
const busy = ref(false)
const message = ref('')
const stale = ref(false)
const impact = ref<Impact | null>(null)
const controller = new AbortController()
const { signal } = controller
const days = computed(() => choice.value === 'custom' ? Number(custom.value) : choice.value)
const valid = computed(() => choice.value !== 'custom' ||
  (/^\d{1,5}$/.test(custom.value) && Number(custom.value) > 0 && Number(custom.value) <= 36500))
const canReview = computed(() => valid.value && days.value !== current.value?.days && !busy.value && !stale.value)
const caption = (value: number | null) => value === null ? '长期保留' : value + ' 天'

function report(error: unknown) {
  if (signal.aborted) return
  message.value = error instanceof ApiError ? error.message : '请求未完成，请检查网络后重试。'
  stale.value = error instanceof ApiError && error.status === 409
}

function edit() {
  if (!current.value || !store.isDedicatedAdmin.value) return
  const value = current.value.days
  choice.value = value === null || presets.includes(value) ? value : 'custom'
  custom.value = choice.value === 'custom' ? String(value) : ''
  message.value = ''
  stale.value = false
  impact.value = null
  opened.value = true
}

async function load() {
  busy.value = true
  message.value = ''
  try {
    const data = await apiRequest<Policy>(url, { signal })
    if (signal.aborted) return
    const changed = current.value && data.version !== current.value.version
    current.value = data
    if (changed) emit('changed')
    if (opened.value) edit()
  } catch (reason) {
    report(reason)
  } finally {
    busy.value = false
  }
}

async function review() {
  if (!canReview.value || !current.value) return
  if (days.value === null) {
    impact.value = { keep_from: '', count: 0 }
    return
  }
  busy.value = true
  message.value = ''
  try {
    const data = await apiRequest<Policy & { preview: Impact }>(url, { query: { preview_days: days.value }, signal })
    if (data.version !== current.value.version) {
      stale.value = true
      message.value = '其他窗口已修改保留期限，请重新加载后再确认。'
    } else {
      impact.value = data.preview
    }
  } catch (reason) {
    report(reason)
  } finally {
    busy.value = false
  }
}

async function save() {
  if (!canReview.value || !impact.value || !current.value) return
  busy.value = true
  message.value = ''
  try {
    const data = await apiRequest<Policy>(url, {
      method: 'POST', signal,
      body: { days: days.value, version: current.value.version, keep_from: impact.value.keep_from, confirmed: true }
    })
    if (signal.aborted) return
    current.value = data
    opened.value = false
    store.toast('已更新审计日志保留期限', 'success')
    emit('changed')
  } catch (reason) {
    report(reason)
  } finally {
    busy.value = false
  }
}

onMounted(load)
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <div class="retention-control">
    <template v-if="current">
      <span class="t-sm t-2">保留期限</span>
      <strong>{{ caption(current.days) }}</strong>
      <button v-if="store.isDedicatedAdmin.value" type="button" class="btn btn-sm" @click="edit">设置保留期限</button>
    </template>
    <template v-else-if="!busy">
      <span role="alert" class="t-xs t-error">{{ message }}</span>
      <button class="btn btn-sm" type="button" @click="load">重试</button>
    </template>
  </div>
  <AppModal v-if="current && store.isDedicatedAdmin.value" :open="opened" width="510px"
    :title="impact ? '确认审计日志保留期限' : '审计日志保留期限'" :dismissible="!busy"
    @close="!busy && (opened = false)">
    <div class="retention-body">
      <template v-if="!impact">
        <p>当前为<strong>{{ caption(current.days) }}</strong>。按北京时间计算，今天计为第 1 天。</p>
        <div class="retention-options" role="group" aria-label="保留期限选项">
          <button v-for="n in presets" :key="n" class="btn" type="button" :aria-pressed="choice === n"
            :disabled="busy" @click="choice = n">{{ n }} 天</button>
          <button type="button" class="btn" :aria-pressed="choice === 'custom'" :disabled="busy"
            @click="choice = 'custom'">自定义</button>
          <button type="button" class="btn" :aria-pressed="choice === null" :disabled="busy"
            @click="choice = null">长期保留</button>
        </div>
        <div v-if="choice === 'custom'">
          <label class="retention-custom">
            <span>自定义天数</span>
            <input v-model="custom" class="input" type="text" inputmode="numeric" autocomplete="off"
              :disabled="busy" :aria-invalid="!!custom && !valid" placeholder="1 至 36500" />
            <span>天</span>
          </label>
          <p v-if="custom && !valid" class="t-error t-xs" role="alert">请输入 1 至 36500 之间的整数。</p>
        </div>
        <p class="t-sm t-2">此设置适用于全站审计日志。不会清理会议、项目、季度总结、经验历史或服务运行日志。</p>
      </template>
      <template v-else>
        <p class="retention-diff"><span>{{ caption(current.days) }}</span><span aria-hidden="true">→</span><strong>{{ caption(days) }}</strong></p>
        <template v-if="days !== null">
          <p>保留 <strong class="t-num">{{ impact.keep_from }}</strong> 起的记录。预计清理 <strong class="t-num">{{ impact.count }}</strong> 条过期审计。</p>
          <p>到期记录将立即隐藏，后台每日分批清理。<strong class="t-error">清理后无法恢复。</strong></p>
        </template>
        <p v-else>保存后停止自动清理，仍在库内的记录会重新显示。已清理的记录无法恢复。</p>
      </template>
      <p v-if="message" class="t-error" role="alert">{{ message }}</p>
    </div>
    <template #footer>
      <button type="button" class="btn" :disabled="busy"
        @click="impact && !stale ? (impact = null) : (opened = false)">{{ impact && !stale ? '上一步' : '取消' }}</button>
      <button v-if="stale" type="button" class="btn btn-primary" :disabled="busy" @click="load">重新加载</button>
      <button v-else-if="impact" type="button" class="btn btn-primary" :disabled="!canReview" @click="save">
        {{ busy ? '保存中…' : '确认保存' }}
      </button>
      <button v-else type="button" class="btn btn-primary" :disabled="!canReview" @click="review">
        {{ busy ? '核对中…' : '查看影响' }}
      </button>
    </template>
  </AppModal>
</template>

<style scoped>
.retention-control, .retention-custom, .retention-diff {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}
.retention-control { margin-left: auto; }
.retention-body { display: grid; gap: var(--sp-4); line-height: 1.7; }
.retention-body p { margin: 0; }
.retention-options {
  display: grid;
  grid-template-columns: repeat(3, 1fr) 1.1fr 1.3fr;
  gap: var(--sp-2);
}
.retention-options button { padding-inline: 4px; }
.retention-options [aria-pressed="true"] {
  color: var(--primary);
  background: var(--primary-bg);
  border-color: var(--primary);
  font-weight: 600;
}
.retention-custom input { width: 145px; }
.retention-diff {
  padding: var(--sp-3) var(--sp-4);
  background: var(--primary-bg);
  border-radius: 6px;
}
.retention-diff strong { color: var(--primary); }
</style>
