<script setup lang="ts">
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { onBeforeUnmount, ref } from 'vue'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import { api } from '@/api/client'
import type { Project } from '@/api/types'
import { useAppStore } from '@/stores/app'
import { toDatetimeLocalInput, toIsoWithLocalOffset } from '@/utils/format'

const props = defineProps<{ project: Project; filterStart: string; filterEnd: string; hideTrigger?: boolean }>()
const emit = defineEmits<{ collected: [] }>()
const store = useAppStore()
const open = ref(false)
const busy = ref(false)
const start = ref('')
const end = ref('')
const error = ref('')
const currentSystem = ref('')
const results = ref<{ system: string; text: string; failed: boolean }[]>([])
const pager = useClientPagination(results, 8)
let mounted = true
onBeforeUnmount(() => { mounted = false })

function show() {
  const now = Date.now()
  start.value = props.filterStart ? props.filterStart + 'T00:00:00' : toDatetimeLocalInput(new Date(now - 86400000).toISOString())
  end.value = props.filterEnd ? props.filterEnd + 'T23:59:59' : toDatetimeLocalInput(new Date(now).toISOString())
  error.value = ''
  results.value = []
  pager.resetPage()
  open.value = true
}

function projectPeriod() {
  start.value = props.project.start_date + 'T00:00:00'
  end.value = props.project.end_date + 'T23:59:59'
}

async function collect() {
  if (busy.value) return
  const from = toIsoWithLocalOffset(start.value)
  const until = toIsoWithLocalOffset(end.value)
  if (!from || !until || Date.parse(from) >= Date.parse(until)) {
    error.value = '请选择有效的起止时间，开始时间须早于结束时间'
    return
  }
  const projectId = props.project.id
  const systems = [...(props.project.event_system_ids || [])]
  if (!systems.length) return
  error.value = ''
  results.value = []
  pager.resetPage()
  busy.value = true
  let anySuccess = false
  try {
    for (const system of systems) {
      if (!mounted) break
      currentSystem.value = system
      try {
        const r = await api.collectProjectEvents(projectId, system, from, until)
        anySuccess = true
        results.value.push({ system, text: `返回 ${r.received} 条，新增 ${r.added}，已有 ${r.existing}，跳过 ${r.skipped}`, failed: false })
      } catch (err) {
        results.value.push({ system, text: err instanceof Error ? `采集失败。 ${err.message}` : '采集失败，请重试', failed: true })
      }
    }
  } finally {
    busy.value = false
    currentSystem.value = ''
    if (anySuccess) {
      store.emitLiveSync('event', { projectId })
      if (mounted) emit('collected')
    }
  }
}

defineExpose({ show })
</script>

<template>
  <button v-if="!hideTrigger" type="button" class="btn" @click="show">手动采集</button>
  <AppModal :open="open" title="手动采集生产事件" width="580px" :dismissible="!busy" @close="open = false">
    <p v-if="!project.event_system_ids?.length">请先编辑此项目，填写采集系统 ID。</p>
    <template v-else>
      <div class="form-item">
        <span class="form-label">采集系统</span>
        <div class="system-ids">{{ project.event_system_ids.join('、') }}</div>
      </div>
      <div class="range">
        <label class="form-item"><span class="form-label">开始时间</span>
          <ConfirmedDateTime v-model="start" class="input" type="datetime-local" step="1" :disabled="busy" />
        </label>
        <label class="form-item"><span class="form-label">结束时间</span>
          <ConfirmedDateTime v-model="end" class="input" type="datetime-local" step="1" :disabled="busy" />
        </label>
      </div>
      <button v-if="project.start_date && project.end_date" type="button" class="btn btn-sm" :disabled="busy" @click="projectPeriod">使用项目周期</button>
      <div v-if="error" class="form-error show" role="alert">{{ error }}</div>
      <p v-if="busy" role="status">正在采集 {{ currentSystem }}（{{ results.length + 1 }}/{{ project.event_system_ids.length }}）</p>
      <ul v-if="results.length" class="results" aria-label="各系统采集结果" aria-live="polite">
        <li v-for="row in pager.items.value" :key="row.system" :class="{ 't-error': row.failed }"><b>{{ row.system }}</b> · {{ row.text }}</li>
      </ul>
      <CompactPagination v-model:page="pager.page.value" :page-size="pager.pageSize.value" :total="pager.total.value" unit="个系统" />
    </template>
    <template #footer>
      <button type="button" class="btn" :disabled="busy" @click="open = false">关闭</button>
      <button type="button" class="btn btn-primary" :disabled="busy || !project.event_system_ids?.length" @click="collect">
        {{ busy ? '采集中…' : '开始采集' }}
      </button>
    </template>
  </AppModal>
</template>

<style scoped>
.range { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 13rem), 1fr)); gap: .75rem; }
.range .input { width: 100%; }
.system-ids { overflow-wrap: anywhere; }
.results { padding: 0; list-style: none; }
.results li { padding: .3rem 0; }
</style>
