<script setup lang="ts">
import { computed } from 'vue'
import JiraKeyBadge from '@/components/JiraKeyBadge.vue'
import { jiraAssigneeText, jiraReadFailed, jiraStatusClass, jiraStatusText, syncStateMeta, type JiraFields } from '@/utils/format'
import { classifyJiraFourState } from '@/utils/jiraDisplay'

const props = defineProps<{
  item: JiraFields & {
    title?: string | null
    assignee_name?: string | null
    start_date?: string | null
    end_date?: string | null
    due_date?: string | null
    done?: boolean
    status?: string | null
  }
  issueOnly?: boolean
}>()
const sync = computed(() => syncStateMeta(props.item))
const assignee = computed(() => jiraAssigneeText(props.item))
const lastKnown = computed(() => jiraReadFailed(props.item) && props.item.jira_status?.trim())
const fourState = computed(() =>
  classifyJiraFourState(props.item.jira_status, {
    localDone: props.item.done,
    localStatus: props.item.status
  })
)
</script>

<template>
  <span class="jira-info">
    <JiraKeyBadge
      v-if="item.jira_key"
      :jira-key="item.jira_key"
      :jira-status="item.jira_status"
      :title="item.title"
      :assignee="item.assignee_name"
      :jira-assignee="assignee"
      :start-date="item.start_date"
      :end-date="item.end_date"
      :due-date="item.due_date"
      :local-done="item.done"
      :local-status="item.status"
      :sync-state="item.sync_state"
      :sync-error="item.sync_error"
      align="left"
      compact
    />
    <span v-else-if="item.jira_status" class="jira-workflow">
      <span class="t-xs t-2">{{ lastKnown ? '上次读取' : 'Jira 状态' }}</span>
      <strong class="tag" :class="[jiraStatusClass(item.jira_status), fourState.pillClass]">{{ jiraStatusText(item) }}</strong>
    </span>
    <span v-if="item.jira_key && lastKnown" class="t-xs t-2">
      上次读取：{{ jiraStatusText(item) }}
    </span>
    <template v-if="!issueOnly && sync.label">
      <span class="tag" :class="sync.cls" :title="sync.tip">{{ sync.label }}</span>
      <span v-if="item.sync_error" class="t-xs" :class="sync.cls === 'tag-error' ? 't-error' : 't-2'">
        {{ item.sync_error }}
      </span>
    </template>
  </span>
</template>

<style scoped>
.jira-info {
  display: inline-flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
  min-width: 0;
  max-width: 100%;
  line-height: 1.45;
  white-space: normal;
  overflow-wrap: anywhere;
  text-align: left;
}
.jira-info > span { max-width: 100%; white-space: normal; }
.jira-workflow {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 3px 6px;
}
.jira-workflow strong {
  max-width: 100%;
  font-weight: 500;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
