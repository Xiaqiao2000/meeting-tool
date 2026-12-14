<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import ProjectTimelinePanel from './ProjectTimelinePanel.vue'
import { api } from '@/api/client'
import type { Project } from '@/api/types'
import {
  buildProjectDetailLocation,
  parsePositiveIntQuery,
  parseSafeReturnPath,
  returnLabelForPath
} from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import { projectStatusLabel, projectStatusTagClass } from '@/utils/format'

const route = useRoute()
const store = useAppStore()

const project = ref<Project | null>(null)
const notFound = ref(false)

const projectId = computed(() => Number(route.params.id))
const safeFrom = computed(() => parseSafeReturnPath(route.query.from))
const contextMid = computed(() => parsePositiveIntQuery(route.query.mid))
const rootReturnPath = computed(() => safeFrom.value || '/projects')
const rootReturnLabel = computed(() => returnLabelForPath(rootReturnPath.value))
const rootReturnButtonLabel = computed(() =>
  rootReturnLabel.value.startsWith('返回')
    ? rootReturnLabel.value
    : `返回${rootReturnLabel.value}`
)
const projectDetailLocation = computed(() =>
  buildProjectDetailLocation(projectId.value, {
    from: safeFrom.value,
    mid: contextMid.value
  })
)

let metaReqSeq = 0

async function loadProjectMeta() {
  const seq = ++metaReqSeq
  const id = projectId.value
  if (!id || Number.isNaN(id)) {
    project.value = null
    notFound.value = true
    return
  }
  notFound.value = false
  try {
    const data = await api.getProject(id)
    if (seq !== metaReqSeq || id !== projectId.value) return
    project.value = data
  } catch {
    if (seq !== metaReqSeq || id !== projectId.value) return
    project.value = null
    notFound.value = true
  }
}

watch(
  () => route.params.id,
  () => {
    project.value = null
    loadProjectMeta()
  }
)

let offSync: (() => void) | null = null

onMounted(() => {
  loadProjectMeta()
  offSync = store.onLiveSync((ev) => {
    if (ev.kind === 'project' && (!ev.projectId || ev.projectId === projectId.value)) {
      loadProjectMeta()
    }
  })
})

onBeforeUnmount(() => {
  ++metaReqSeq
  if (offSync) offSync()
})
</script>

<template>
  <div>
    <div class="page-hd">
      <div class="tl-hd-main">
        <div class="t-sm t-3 mb-2 tl-breadcrumb">
          <RouterLink :to="rootReturnPath">{{ rootReturnLabel }}</RouterLink>
          <span> / </span>
          <RouterLink :to="projectDetailLocation">
            {{ project?.name || `项目 #${projectId}` }}
          </RouterLink>
          <span> / </span>
          <span class="t-1">时间线</span>
        </div>
        <div class="flex items-center gap-3 tl-title-row">
          <h1 class="t-h1 tl-title">{{ project ? `${project.name} · 时间线` : '项目时间线' }}</h1>
          <span v-if="project" class="tag" :class="projectStatusTagClass(project.status)">
            {{ projectStatusLabel(project.status) }}
          </span>
        </div>
      </div>

      <div class="flex gap-2">
        <RouterLink :to="projectDetailLocation" class="btn">‹ 返回项目详情</RouterLink>
      </div>
    </div>

    <div v-if="notFound" class="panel empty">
      <div class="ico">▢</div>
      <p>项目不存在或无权访问</p>
      <RouterLink :to="rootReturnPath" class="btn btn-primary btn-sm">
        {{ rootReturnButtonLabel }}
      </RouterLink>
    </div>

    <ProjectTimelinePanel v-else :project-id="projectId" :embedded="false" />
  </div>
</template>

<style scoped>
.page-hd {
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.tl-hd-main {
  min-width: 0;
}
.tl-breadcrumb,
.tl-title {
  overflow-wrap: anywhere;
}
.tl-title-row {
  flex-wrap: wrap;
}
</style>
