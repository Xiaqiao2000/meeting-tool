<script setup lang="ts">
import { ref } from 'vue'
import AppModal from '@/components/AppModal.vue'
import { api, ApiError } from '@/api/client'
import type { ProjectSummary } from '@/api/types'
import { useAppStore } from '@/stores/app'

const props = defineProps<{ summary: ProjectSummary }>()
const emit = defineEmits<{ close: []; refresh: [] }>()
const store = useAppStore()
const busy = ref(false)
const error = ref('')

async function remove() {
  if (busy.value) return
  error.value = ''
  busy.value = true
  const row = props.summary
  try {
    await api.deleteProjectSummary(row.project_id, row.id, row.version)
    store.emitLiveSync('summary', { projectId: row.project_id })
    store.toast('项目总结已删除', 'success')
  } catch (err) {
    if (!(err instanceof ApiError) || ![404, 409].includes(err.status)) {
      error.value = err instanceof Error ? err.message : '删除失败，请重试'
      return
    }
    store.toast(err.status === 409 ? '总结已被修改，请核对最新内容后再删除' : '该总结已不存在', 'error')
  } finally {
    busy.value = false
  }
  emit('close')
  emit('refresh')
}
</script>

<template>
  <AppModal :open="true" title="删除项目总结" :dismissible="!busy" @close="emit('close')">
    <p>确认删除「{{ summary.project_name }}」从 {{ summary.start_date }} 至 {{ summary.end_date }} 的总结？已复制到会议的内容会保留。</p>
    <p v-if="error" class="form-error show" role="alert">{{ error }}</p>
    <template #footer>
      <button type="button" class="btn" :disabled="busy" @click="emit('close')">取消</button>
      <button type="button" class="btn btn-danger" :disabled="busy" @click="remove">{{ busy ? '删除中…' : '确认删除' }}</button>
    </template>
  </AppModal>
</template>
