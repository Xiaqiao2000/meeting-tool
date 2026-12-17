<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Project, ProjectNote, WritingGenerateResponse } from '@/api/types'
import { useAppStore } from '@/stores/app'
import { knowledgePreviewText, noteTextIssue, type KnowledgeText } from '@/utils/personalDrafts'
import type PersonalDrafts from './PersonalDrafts.vue'
import AppModal from './AppModal.vue'
import AiWritingPanel from './AiWritingPanel.vue'

const props = defineProps<{
  note?: ProjectNote | null
  notes?: ProjectNote[]
  personal: InstanceType<typeof PersonalDrafts> | null
  canBring?: boolean
  publishableProjects?: Pick<Project, 'id' | 'name'>[]
  saving?: boolean
}>()
const emit = defineEmits<{
  close: []
  bring: [text: KnowledgeText, done: () => void]
}>()
const store = useAppStore()
const panel = ref<InstanceType<typeof AiWritingPanel> | null>(null)

const sourceNotes = computed<ProjectNote[]>(() => {
  if (props.notes && props.notes.length > 0) return props.notes.slice(0, 10)
  return props.note ? [props.note] : []
})
const isMulti = computed(() => sourceNotes.value.length > 1)
const sourceProjectId = computed(() => {
  const first = sourceNotes.value[0]?.project_id ?? null
  return sourceNotes.value.every(n => n.project_id === first) ? first : null
})
const crossProject = computed(() => isMulti.value && !sourceProjectId.value)
const selectedTargetId = ref<number | null>(null)
const targetProjectId = computed(() => sourceProjectId.value ??
  props.publishableProjects?.find(p => p.id === selectedTargetId.value)?.id ?? null)
const canStartNote = computed(() => {
  if (!props.publishableProjects) return props.canBring
  return crossProject.value
    ? props.publishableProjects.length > 0
    : props.publishableProjects.some(p => p.id === sourceProjectId.value)
})
const modalTitle = computed(() =>
  isMulti.value
    ? `融合提炼 SOP（${sourceNotes.value.length} 条经验）`
    : `提炼处理步骤 · ${sourceNotes.value[0]?.title || ''}`
)
const privacyText = computed(() => {
  if (crossProject.value) return '跨项目融合的私稿不绑定项目。带入新建时请选择目标项目，只保留该项目的关联事项。'
  return isMulti.value
    ? `融合所选 ${sourceNotes.value.length} 条经验为标准化处理步骤，带入新建时自动保留标签与关联。`
    : '提炼这条经验为标准化处理步骤，带入新建时自动保留标签与关联。'
})

function requestClose() {
  if (panel.value?.confirmDiscardEdits() !== false) emit('close')
}

async function handleBring(doc: WritingGenerateResponse, verify: () => Promise<boolean>, done: () => void) {
  const target = targetProjectId.value
  if (!target || !canStartNote.value || !await verify()) return
  if (target !== targetProjectId.value || !canStartNote.value) return
  const text = knowledgePreviewText(doc, target, sourceNotes.value)
  const issue = noteTextIssue(text)
  if (issue) return store.toast(issue, 'info')
  emit('bring', text, done)
}
</script>

<template>
  <AppModal
    v-if="sourceNotes.length > 0"
    :open="true"
    :title="modalTitle"
    width="860px"
    :dismissible="!saving && !personal?.busy"
    @close="requestClose"
  >
    <div v-if="isMulti" class="multi-sources t-xs t-2">
      <span>参与融合：</span>
      <span v-for="item in sourceNotes" :key="item.id" class="tag tag-default">{{ item.title }}</span>
    </div>
    <AiWritingPanel
      ref="panel"
      scene="knowledge"
      :note-id="isMulti ? null : sourceNotes[0]?.id"
      :note-ids="isMulti ? sourceNotes.map(n => n.id) : undefined"
      :project-id="sourceProjectId"
      compact
      extraction-dialog
      generate-label="重新提炼"
      regenerate-label="重新提炼"
      :privacy-text="privacyText"
      :draft-busy="saving || personal?.busy"
      @cleared="emit('close')"
    >
      <template #draft-actions="{ doc, busy, verify, done }">
        <button type="button" class="btn btn-sm" :disabled="busy" @click="personal?.savePreview(doc, sourceProjectId, verify)">
          保存为我的草稿
        </button>
        <select v-if="crossProject && canStartNote" v-model="selectedTargetId" class="select select-sm sop-target"
          aria-label="选择带入项目" :disabled="busy">
          <option :value="null" disabled>选择带入项目</option>
          <option v-for="project in publishableProjects" :key="project.id" :value="project.id">
            {{ project.name }}
          </option>
        </select>
        <button
          v-if="canStartNote"
          type="button"
          class="btn btn-sm btn-primary"
          :disabled="busy || !targetProjectId"
          @click="handleBring(doc, verify, done)"
        >
          带入新建（含标签与关联）
        </button>
        <span v-else class="t-xs t-2">{{ crossProject ? '暂无可发布的项目' : '当前项目无发布权限' }}，可先存为私稿。</span>
      </template>
    </AiWritingPanel>
    <template #footer>
      <button type="button" class="btn" :disabled="saving || personal?.busy" @click="requestClose">关闭</button>
    </template>
  </AppModal>
</template>

<style scoped>
.sop-target { width: 15em; max-width: 100%; }
.multi-sources {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: var(--sp-3);
}
</style>
