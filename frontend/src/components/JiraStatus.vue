<script setup lang="ts">
import { computed } from 'vue'
import { jiraAssigneeText, jiraReadFailed, jiraStatusClass, jiraStatusText, syncStateMeta, type JiraFields } from '@/utils/format'

const props = defineProps<{ item: JiraFields; issueOnly?: boolean }>()
const sync = computed(() => syncStateMeta(props.item))
const assignee = computed(() => jiraAssigneeText(props.item))
const lastKnown = computed(() => jiraReadFailed(props.item) && props.item.jira_status?.trim())
</script>

<template>
  <span class="jira-info" :title="assignee ? `Jira 经办人：${assignee}` : undefined">
    <span v-if="item.jira_key" class="t-num t-xs t-2">{{ item.jira_key }}</span>
    <span v-if="item.jira_key || item.jira_status" class="jira-workflow">
      <span class="t-xs t-2">{{ lastKnown ? '上次读取' : 'Jira 状态' }}</span>
      <strong class="tag" :class="jiraStatusClass(item.jira_status)">{{ jiraStatusText(item) }}</strong>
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
