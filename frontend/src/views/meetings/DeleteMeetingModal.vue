<script setup lang="ts">
import { ref } from 'vue'
import AppModal from '@/components/AppModal.vue'
import { api } from '@/api/client'
import type { Meeting } from '@/api/types'
import { useAppStore } from '@/stores/app'

const props = defineProps<{ meeting: Meeting }>()
const emit = defineEmits<{ close: []; deleted: []; refresh: [] }>()
const store = useAppStore()
const saving = ref(false)

async function remove() {
  if (saving.value || !store.canDeleteMeeting(props.meeting)) return
  saving.value = true
  try {
    await api.deleteMeeting(props.meeting.id, props.meeting.version)
    store.emitLiveSync('meeting', { meetingId: props.meeting.id })
    store.toast('会议已删除', 'success')
    emit('deleted')
  } catch (err) {
    store.notifyError(err, '删除会议失败')
    emit('refresh')
    emit('close')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AppModal open title="删除会议" width="440px" :dismissible="!saving" @close="emit('close')">
    <p>确认删除「<b>{{ meeting.title }}</b>」？删除后会议和纪要将从界面移除，项目和待办保留。</p>
    <template #footer>
      <button type="button" class="btn" :disabled="saving" @click="emit('close')">取消</button>
      <button type="button" class="btn btn-danger" :disabled="saving" @click="remove">
        {{ saving ? '删除中…' : '确认删除' }}
      </button>
    </template>
  </AppModal>
</template>
