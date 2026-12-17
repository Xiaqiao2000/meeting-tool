<script setup lang="ts">
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { computed, nextTick, reactive, ref, useId, watch } from 'vue'
import AppDrawer from '@/components/AppDrawer.vue'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { api, ApiError } from '@/api/client'
import type { Project, ProjectStatus, Todo } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import { todoStatusMeta } from '@/utils/format'

const props = withDefaults(
  defineProps<{
    open: boolean
    project?: Project | null
    defaultGroupId?: number | null
    projectTodos?: Todo[]
  }>(),
  {
    project: null,
    defaultGroupId: null,
    projectTodos: () => []
  }
)

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'saved', project: Project): void
}>()

const store = useAppStore()

const saving = ref(false)
const personKeyword = ref('')
const followerGridRef = ref<HTMLElement | null>(null)
const systemIdInput = ref('')
const cachedProjectTodos = ref<Todo[]>([])
const openedVersion = ref(0)
const conflictMsg = ref('')
const refreshingConflict = ref(false)

const form = reactive({
  name: '',
  group_id: null as number | null,
  event_system_ids: [] as string[],
  reporter: '',
  followers: [] as string[],
  start_date: '',
  end_date: '',
  status: 'active' as ProjectStatus,
  risk: ''
})

const customGroup = ref(false)
const customName = ref('')
const groupFieldId = useId()
const previousOrdinaryChoice = ref<number | null | 'custom'>(null)
const groupChoice = computed<number | null | 'custom'>({
  get: () => customGroup.value ? 'custom' : form.group_id,
  set(value) {
    customGroup.value = value === 'custom'
    form.group_id = value === 'custom' ? null : value
    errors.group = ''
  }
})

const errors = reactive({
  group: '',
  name: '',
  reporter: '',
  followers: '',
  date: '',
  risk: ''
})

const interceptModal = reactive({
  open: false,
  personId: '',
  todos: [] as Todo[]
})

const isEdit = computed(() => Boolean(props.project?.id))
const selfUserId = computed(() => store.state.user?.id || '')
const mustIncludeSelfOnCreate = computed(() => Boolean(store.isSre.value && !isEdit.value))
const SRE_CREATE_INVOLVE_MSG = 'SRE 新建项目须将本人设为汇报人或跟进人之一'

const sreCreateSatisfied = computed(() => {
  if (!mustIncludeSelfOnCreate.value || !selfUserId.value) return true
  return form.reporter === selfUserId.value || form.followers.includes(selfUserId.value)
})

const isSelectedEventsGroup = computed(() => {
  if (form.group_id !== null && form.group_id !== undefined) {
    const g = store.state.groups.find((item) => item.id === Number(form.group_id))
    if (g) return g.kind === 'events'
  }
  if (props.project && form.group_id === props.project.group_id) {
    return props.project.group_kind === 'events'
  }
  return false
})

const availableGroups = computed(() => {
  const list = store.activeGroups.value.slice()
  if (props.project?.group_id) {
    const exists = list.some((g) => g.id === props.project?.group_id)
    if (!exists) {
      const raw = store.state.groups.find((g) => g.id === props.project?.group_id)
      if (raw) list.push(raw)
    }
  }
  return list
})

const eventGroup = computed(() => availableGroups.value.find(g => g.kind === 'events'))
const ordinaryGroups = computed(() => availableGroups.value.filter(g => g.kind !== 'events'))

function selectEventGroup(id: number) {
  previousOrdinaryChoice.value = groupChoice.value
  groupChoice.value = id
}

const selectableReporters = computed(() => {
  const list = store.selectableActivePeople.value.slice()
  if (form.reporter && !list.some((p) => p.id === form.reporter)) {
    const raw = store.personOf(form.reporter)
    if (raw) {
      list.unshift(raw)
    } else {
      list.unshift({
        id: form.reporter,
        name: store.personName(form.reporter),
        role: 'member',
        active: false
      })
    }
  }
  return list
})

const canAddReporterAsFollower = computed(() => {
  if (!form.reporter || store.isPickerHiddenPerson(form.reporter)) return false
  const p = store.personOf(form.reporter)
  return Boolean(p && p.active && p.role !== 'pending')
})

const filteredActivePeople = computed(() => {
  const kw = personKeyword.value.trim().toLowerCase()
  const base = store.selectableActivePeople.value
  if (!kw) return base
  return base.filter(
    (p) =>
      p.name.toLowerCase().includes(kw) ||
      p.id.toLowerCase().includes(kw) ||
      (p.dept && p.dept.toLowerCase().includes(kw))
  )
})

const interceptTodosSource = computed(() => interceptModal.todos)
const interceptTodosPagination = useClientPagination(interceptTodosSource, 8)

const allFilteredFollowersSelected = computed(
  () =>
    filteredActivePeople.value.length > 0 &&
    filteredActivePeople.value.every((p) => form.followers.includes(p.id))
)

const removableFollowersCount = computed(
  () => form.followers.filter((uid) => !store.isPickerHiddenPerson(uid)).length
)

watch(personKeyword, () => {
  if (followerGridRef.value) {
    followerGridRef.value.scrollTop = 0
  }
})

const effectiveProjectTodos = computed(() => {
  if (props.projectTodos && props.projectTodos.length > 0) {
    return props.projectTodos
  }
  return cachedProjectTodos.value
})

async function ensureTodosLoaded(projectId: number) {
  if (props.projectTodos && props.projectTodos.length > 0) return
  try {
    const list = await api.listTodos({ project_id: projectId })
    if (props.open && props.project?.id === projectId) cachedProjectTodos.value = list
  } catch {
    if (props.open && props.project?.id === projectId) cachedProjectTodos.value = []
  }
}

function resetErrors() {
  errors.name = ''
  errors.group = ''
  errors.reporter = ''
  errors.followers = ''
  errors.date = ''
  errors.risk = ''
}

watch(
  () => props.open,
  (val) => {
    if (!val) return
    customGroup.value = false
    customName.value = ''
    previousOrdinaryChoice.value = null
    resetErrors()
    conflictMsg.value = ''
    refreshingConflict.value = false
    personKeyword.value = ''
    systemIdInput.value = ''
    void nextTick(() => {
      if (followerGridRef.value) {
        followerGridRef.value.scrollTop = 0
      }
    })
    cachedProjectTodos.value = []
    if (props.project) {
      openedVersion.value = props.project.version
      form.name = props.project.name || ''
      form.group_id = props.project.group_id ?? null
      form.event_system_ids = Array.from(
        new Set((props.project.event_system_ids || []).map((s) => s.trim()).filter(Boolean))
      )
      form.reporter = props.project.reporter || store.state.user?.id || ''
      form.followers = Array.from(new Set(props.project.followers || []))
      form.start_date = props.project.start_date || ''
      form.end_date = props.project.end_date || ''
      form.status = props.project.status || 'active'
      form.risk = props.project.risk || ''
      ensureTodosLoaded(props.project.id)
    } else {
      const defaultReporter =
        mustIncludeSelfOnCreate.value && selfUserId.value
          ? selfUserId.value
          : store.selectableActivePeople.value.some((p) => p.id === store.state.user?.id)
            ? store.state.user?.id || ''
            : store.selectableActivePeople.value[0]?.id || ''
      form.name = ''
      form.group_id = props.defaultGroupId ?? null
      form.event_system_ids = []
      form.reporter = defaultReporter
      form.followers = []
      form.start_date = ''
      form.end_date = ''
      form.status = 'active'
      form.risk = ''
      openedVersion.value = 0
    }
  }
)

function commitSystemIdInput() {
  const raw = systemIdInput.value.trim()
  if (!raw) {
    systemIdInput.value = ''
    return
  }
  const tokens = raw
    .split(/[,，;；\s]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  for (const tok of tokens) {
    if (!form.event_system_ids.includes(tok)) {
      form.event_system_ids.push(tok)
    }
  }
  systemIdInput.value = ''
}

function onSystemIdInputChange() {
  if (/[,，;；]/.test(systemIdInput.value)) {
    commitSystemIdInput()
  }
}

function removeSystemId(sid: string) {
  const idx = form.event_system_ids.indexOf(sid)
  if (idx >= 0) {
    form.event_system_ids.splice(idx, 1)
  }
}

function unfinishedTodosOf(username: string): Todo[] {
  if (!props.project) return []
  return effectiveProjectTodos.value.filter(
    (t) => t.project_id === props.project?.id && t.assignee === username && t.status !== 'done'
  )
}

function toggleFollower(username: string) {
  if (store.isPickerHiddenPerson(username)) return
  const idx = form.followers.indexOf(username)
  if (idx >= 0) {
    if (isEdit.value) {
      const openList = unfinishedTodosOf(username)
      if (openList.length > 0) {
        interceptModal.personId = username
        interceptModal.todos = openList
        interceptTodosPagination.resetPage()
        interceptModal.open = true
        return
      }
    }
    form.followers.splice(idx, 1)
  } else {
    form.followers.push(username)
    errors.followers = ''
  }
}

function removeFollowerChip(username: string) {
  if (store.isPickerHiddenPerson(username)) return
  if (!form.followers.includes(username)) return
  toggleFollower(username)
}

function onFollowerCheckboxChange(username: string, ev: Event) {
  toggleFollower(username)
  const target = ev.target as HTMLInputElement | null
  if (target) {
    target.checked = form.followers.includes(username)
  }
}

function selectAllFilteredFollowers() {
  let added = false
  for (const p of filteredActivePeople.value) {
    if (store.isPickerHiddenPerson(p.id)) continue
    if (!form.followers.includes(p.id)) {
      form.followers.push(p.id)
      added = true
    }
  }
  if (added) {
    errors.followers = ''
  }
}

function clearAllFollowers() {
  const kept: string[] = []
  let firstBlockedUid = ''
  let firstBlockedTodos: Todo[] = []
  for (const uid of form.followers) {
    if (store.isPickerHiddenPerson(uid)) {
      kept.push(uid)
      continue
    }
    if (isEdit.value) {
      const openList = unfinishedTodosOf(uid)
      if (openList.length > 0) {
        kept.push(uid)
        if (!firstBlockedUid) {
          firstBlockedUid = uid
          firstBlockedTodos = openList
        }
        continue
      }
    }
  }
  form.followers = kept
  if (firstBlockedUid) {
    interceptModal.personId = firstBlockedUid
    interceptModal.todos = firstBlockedTodos
    interceptTodosPagination.resetPage()
    interceptModal.open = true
  }
}

function addSelfAsFollower() {
  if (!selfUserId.value) return
  if (!form.followers.includes(selfUserId.value)) {
    form.followers.push(selfUserId.value)
  }
  errors.followers = ''
}

function onReporterChange() {
  errors.reporter = ''
  if (sreCreateSatisfied.value && errors.followers === SRE_CREATE_INVOLVE_MSG) {
    errors.followers = ''
  }
}

function selectReporterAsFollower() {
  if (form.reporter && !form.followers.includes(form.reporter)) {
    if (store.isPickerHiddenPerson(form.reporter)) {
      return
    }
    const p = store.personOf(form.reporter)
    if (p && (!p.active || p.role === 'pending')) {
      store.toast(
        p.role === 'pending' ? '待开通账号无法添加为跟进人' : '该人员已停用，无法添加为跟进人',
        'error'
      )
      return
    }
    form.followers.push(form.reporter)
    errors.followers = ''
  }
}

function validate(): boolean {
  resetErrors()
  let ok = true
  if (customGroup.value && !customName.value.trim()) {
    errors.group = '请填写普通分组名称'
    ok = false
  }

  const name = form.name.trim()
  if (!name) {
    errors.name = '请输入项目名称'
    ok = false
  } else if (name.length > 40) {
    errors.name = '项目名称不能超过 40 个字'
    ok = false
  }

  if (!form.reporter) {
    errors.reporter = '请选择汇报人'
    ok = false
  } else {
    const rep = store.personOf(form.reporter)
    if (rep && (!rep.active || rep.role === 'pending')) {
      errors.reporter =
        rep.role === 'pending'
          ? '待开通账号不能作为汇报人'
          : '当前汇报人已停用，请更换为启用中的成员'
      ok = false
    }
  }

  const uniqueFollowers = Array.from(new Set(form.followers.filter(Boolean)))
  form.followers = uniqueFollowers
  if (uniqueFollowers.length === 0) {
    errors.followers = '至少选择一名跟进人'
    ok = false
  } else {
    const invalidFollower = uniqueFollowers.find((uid) => {
      const p = store.personOf(uid)
      return p && (!p.active || p.role === 'pending')
    })
    if (invalidFollower) {
      const p = store.personOf(invalidFollower)
      errors.followers =
        p?.role === 'pending'
          ? `账号「${store.personName(invalidFollower)}」尚未开通，请先移出`
          : `成员「${store.personName(invalidFollower)}」已停用，请先移出`
      ok = false
    } else if (
      mustIncludeSelfOnCreate.value &&
      selfUserId.value &&
      form.reporter !== selfUserId.value &&
      !uniqueFollowers.includes(selfUserId.value)
    ) {
      errors.followers = SRE_CREATE_INVOLVE_MSG
      ok = false
    }
  }

  if (form.start_date && form.end_date && form.start_date > form.end_date) {
    errors.date = '开始时间不能晚于结束时间'
    ok = false
  }

  if (form.risk.trim().length > 300) {
    errors.risk = '风险与需协调说明不能超过 300 字'
    ok = false
  }

  // Double-check removed followers against unfinished todos when editing
  if (ok && props.project) {
    const origFollowers = props.project.followers || []
    const removed = origFollowers.filter((uid) => !uniqueFollowers.includes(uid))
    for (const uid of removed) {
      const openList = unfinishedTodosOf(uid)
      if (openList.length > 0) {
        interceptModal.personId = uid
        interceptModal.todos = openList
        interceptTodosPagination.resetPage()
        interceptModal.open = true
        return false
      }
    }
  }

  return ok
}

async function refreshConflictVersion() {
  if (!props.project || refreshingConflict.value) return
  refreshingConflict.value = true
  try {
    const fresh = await api.getProject(props.project.id)
    if (!props.open || props.project?.id !== fresh.id) return
    openedVersion.value = fresh.version
    conflictMsg.value = '已同步服务器最新版本号，当前表单草稿已保留，确认无误后可重新保存。'
    store.toast('已同步最新项目版本，可核对后重新保存', 'info')
  } catch (err) {
    store.notifyError(err, '刷新项目最新版本失败')
  } finally {
    refreshingConflict.value = false
  }
}

async function handleSave() {
  if (saving.value || refreshingConflict.value) return
  if (isSelectedEventsGroup.value) {
    commitSystemIdInput()
  }
  if (!validate()) return
  saving.value = true
  try {
    const groupVal =
      form.group_id === null || form.group_id === undefined || String(form.group_id) === ''
        ? null
        : Number(form.group_id)

    const cleanSystemIds = Array.from(
      new Set(form.event_system_ids.map((s) => s.trim()).filter(Boolean))
    )

    const payload = {
      name: form.name.trim(),
      ...(customGroup.value ? { group_name: customName.value.trim() } : { group_id: groupVal }),
      ...(isSelectedEventsGroup.value ? { event_system_ids: cleanSystemIds } : {}),
      reporter: form.reporter,
      followers: Array.from(new Set(form.followers)),
      status: form.status,
      start_date: form.start_date ? form.start_date : null,
      end_date: form.end_date ? form.end_date : null,
      risk: form.risk.trim()
    }

    let saved: Project
    if (props.project) {
      saved = await api.updateProject(props.project.id, {
        ...payload,
        version: openedVersion.value
      })
      store.toast('项目已保存', 'success')
    } else {
      saved = await api.createProject(payload)
      const firstCollection = cleanSystemIds.length && isSelectedEventsGroup.value
      const message = firstCollection && form.start_date && form.end_date
        ? '项目已创建，已安排按项目周期首次采集'
        : firstCollection ? '项目已创建。未填写完整周期，可到事件列表手动采集' : '项目已创建'
      store.toast(message, 'success')
    }

    conflictMsg.value = ''
    if (customGroup.value) {
      await store.refreshCatalog()
      store.emitLiveSync('catalog')
    }
    store.emitLiveSync('project', { projectId: saved.id })
    emit('saved', saved)
    emit('close')
  } catch (err) {
    if (props.project && err instanceof ApiError && err.status === 409) {
      conflictMsg.value =
        err.message || '该项目已被其他人更新，当前草稿已保留。请点击刷新版本号核对后再保存。'
    }
    store.notifyError(err, props.project ? '保存项目失败' : '创建项目失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AppDrawer :open="open" :title="isEdit ? '编辑项目' : '新建项目'" width="640px" @close="emit('close')">
    <form @submit.prevent="handleSave">
      <div v-if="conflictMsg" class="drawer-conflict-box mb-3" role="alert">
        <span>⚠ {{ conflictMsg }}</span>
        <button
          type="button"
          class="btn btn-sm"
          :disabled="refreshingConflict || saving"
          @click="refreshConflictVersion"
        >
          {{ refreshingConflict ? '刷新中…' : '同步最新版本号' }}
        </button>
      </div>
      <div class="form-item">
        <label class="form-label">项目名称<span class="req">*</span></label>
        <input
          v-model="form.name"
          type="text"
          class="input"
          :class="{ 'input-error': errors.name }"
          maxlength="40"
          placeholder="如：核心网割接回退预案"
          @input="errors.name = ''"
        />
        <div class="flex justify-between items-center">
          <div class="form-error" :class="{ show: Boolean(errors.name) }">{{ errors.name }}</div>
          <div class="form-tip" style="margin-left: auto">{{ form.name.trim().length }}/40</div>
        </div>
      </div>

      <fieldset class="form-item group-field">
        <legend class="form-label">所属分组</legend>
        <div v-if="eventGroup" class="group-types">
          <label class="group-type" :class="{ chosen: !isSelectedEventsGroup }">
            <input type="radio" :name="groupFieldId" :checked="!isSelectedEventsGroup" @change="groupChoice = previousOrdinaryChoice" />
            <span class="group-type-copy">
              <strong>普通分组</strong>
              <small>{{ store.canManageGroups.value ? '选择已有分组或填写新名称' : '选择项目所属的普通分组' }}</small>
            </span>
          </label>
          <label class="group-type event-type" :class="{ chosen: isSelectedEventsGroup }">
            <input type="radio" :name="groupFieldId" :checked="isSelectedEventsGroup" @change="selectEventGroup(eventGroup.id)" />
            <span class="group-type-copy">
              <span class="group-type-title">
                <strong>{{ eventGroup.name }}</strong>
                <span class="tag tag-event-group">内置事件组</span>
              </span>
              <small>按关联系统自动采集生产事件</small>
            </span>
          </label>
        </div>
        <select v-if="!eventGroup || !isSelectedEventsGroup" v-model="groupChoice" class="select" aria-label="选择普通分组">
          <option :value="null">未分组</option>
          <option v-for="g in ordinaryGroups" :key="g.id" :value="g.id">
            {{ g.name }}{{ !g.active ? '（已停用）' : '' }}
          </option>
          <option v-if="store.canManageGroups.value" value="custom">＋ 自定义普通分组…</option>
        </select>
        <template v-if="customGroup">
          <input v-model="customName" class="input mt-2" maxlength="60" aria-label="普通分组名称"
            placeholder="填写名称，同名普通分组将复用" @input="errors.group = ''" />
          <div v-if="errors.group" class="form-error show">{{ errors.group }}</div>
        </template>
      </fieldset>

      <div v-if="isSelectedEventsGroup" class="form-item">
        <label class="form-label">关联事件系统 ID</label>
        <div class="system-id-row">
          <input
            v-model="systemIdInput"
            type="text"
            class="input system-id-input"
            placeholder="输入系统 ID（如 DASP），按回车或逗号添加"
            @input="onSystemIdInputChange"
            @keydown.enter.prevent="commitSystemIdInput"
            @blur="commitSystemIdInput"
          />
          <button
            type="button"
            class="btn btn-sm"
            :disabled="!systemIdInput.trim()"
            @click="commitSystemIdInput"
          >
            + 添加
          </button>
        </div>
        <div v-if="form.event_system_ids.length > 0" class="chip-group mt-2">
          <span
            v-for="sid in form.event_system_ids"
            :key="sid"
            class="tag tag-processing follower-chip"
          >
            <span class="t-num">{{ sid }}</span>
            <span
              class="follower-chip-remove"
              title="移除系统 ID"
              @click="removeSystemId(sid)"
            >
              ✕
            </span>
          </span>
        </div>
        <div class="form-tip">
          可配置多个系统。新建时填齐起止日期，保存后会按项目周期采集一次。
        </div>
      </div>

      <div class="form-item">
        <label class="form-label">汇报人<span class="req">*</span></label>
        <div class="reporter-row">
          <select
            v-model="form.reporter"
            class="select reporter-select"
            :class="{ 'input-error': errors.reporter }"
            @change="onReporterChange"
          >
            <option value="" disabled>请选择汇报人</option>
            <option
              v-for="p in selectableReporters"
              :key="p.id"
              :value="p.id"
              :disabled="store.isPickerHiddenPerson(p.id) || !p.active || p.role === 'pending'"
            >
              {{ p.name }} ({{ p.id }}){{
                store.isPickerHiddenPerson(p.id)
                  ? ' · 历史保留'
                  : p.role === 'pending'
                    ? ' · 待开通'
                    : !p.active
                      ? ' · 已停用'
                      : ''
              }}
            </option>
          </select>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="!canAddReporterAsFollower"
            title="将汇报人一并加入跟进人"
            @click="selectReporterAsFollower"
          >
            + 设为跟进人
          </button>
        </div>
        <div v-if="!store.isManager.value && isEdit" class="form-tip">
          变更汇报人后，您将不再拥有该项目的{{ isSelectedEventsGroup ? '资料管理权限' : '资料与里程碑管理权限' }}
        </div>
        <div
          v-else-if="mustIncludeSelfOnCreate"
          class="form-tip sre-create-tip"
          :class="{ 'sre-create-tip-warn': !sreCreateSatisfied }"
        >
          <span>{{ SRE_CREATE_INVOLVE_MSG }}</span>
          <button
            v-if="!sreCreateSatisfied"
            type="button"
            class="btn btn-sm"
            @click="addSelfAsFollower"
          >
            + 将本人加入跟进人
          </button>
        </div>
        <div class="form-error" :class="{ show: Boolean(errors.reporter) }">{{ errors.reporter }}</div>
      </div>

      <div class="form-item">
        <div class="followers-hd mb-2">
          <label class="form-label" style="margin-bottom: 0">
            跟进人<span class="req">*</span>
            <span v-if="!isSelectedEventsGroup" class="t-xs t-3">（待办仅可指派给跟进人）</span>
          </label>
          <div class="followers-hd-ops">
            <span class="t-xs t-2 t-num">已选 <b>{{ form.followers.length }}</b> 人</span>
            <button
              type="button"
              class="follower-quick-btn"
              :disabled="filteredActivePeople.length === 0 || allFilteredFollowersSelected"
              @click="selectAllFilteredFollowers"
            >
              {{ personKeyword.trim() ? '全选匹配' : '全选' }}
            </button>
            <button
              type="button"
              class="follower-quick-btn"
              :disabled="removableFollowersCount === 0"
              @click="clearAllFollowers"
            >
              清空
            </button>
          </div>
        </div>

        <input
          v-model="personKeyword"
          type="search"
          class="input follower-search-input mb-2"
          placeholder="搜索姓名或账号"
          aria-label="搜索跟进人"
        />

        <div ref="followerGridRef" class="follower-picker-grid">
          <label
            v-for="p in filteredActivePeople"
            :key="p.id"
            class="follower-option"
            :class="{ checked: form.followers.includes(p.id) }"
            :title="`${p.name} (${p.id})`"
          >
            <input
              type="checkbox"
              :checked="form.followers.includes(p.id)"
              @change="onFollowerCheckboxChange(p.id, $event)"
            />
            <span class="ellipsis">{{ p.name }}</span>
          </label>
          <div v-if="filteredActivePeople.length === 0" class="follower-empty t-xs t-3">
            无匹配人员
          </div>
        </div>

        <div class="selected-followers-sec">
          <span class="t-xs t-3 selected-followers-lbl">已选人员</span>
          <div v-if="form.followers.length > 0" class="selected-follower-chips">
            <template v-for="uid in form.followers" :key="uid">
              <span
                v-if="store.isPickerHiddenPerson(uid)"
                class="follower-pill is-readonly"
                title="历史保留账号，仅管理员可调整"
              >
                <span>{{ store.personName(uid) }}（历史保留）</span>
              </span>
              <button
                v-else
                type="button"
                class="follower-pill"
                :aria-label="`移除${store.personName(uid)}`"
                @click="removeFollowerChip(uid)"
              >
                <span>{{ store.personName(uid) }}</span>
                <span class="follower-pill-x" aria-hidden="true">×</span>
              </button>
            </template>
          </div>
          <div v-else class="form-tip">尚未选择跟进人（请至少勾选一名项目跟进人）</div>
        </div>
        <div class="form-error" :class="{ show: Boolean(errors.followers) }">{{ errors.followers }}</div>
      </div>

      <div class="form-two-col">
        <div class="form-item flex-1">
          <label class="form-label">计划开始日期</label>
          <ConfirmedDateTime
            v-model="form.start_date"
            type="date"
            class="input"
            :class="{ 'input-error': errors.date }"
            @update:model-value="errors.date = ''"
          />
        </div>
        <div class="form-item flex-1">
          <label class="form-label">计划结束日期</label>
          <ConfirmedDateTime
            v-model="form.end_date"
            type="date"
            class="input"
            :class="{ 'input-error': errors.date }"
            @update:model-value="errors.date = ''"
          />
        </div>
      </div>
      <div
        v-if="errors.date"
        class="form-error show"
        style="margin-top: calc(-1 * var(--sp-3)); margin-bottom: var(--sp-3)"
      >
        {{ errors.date }}
      </div>

      <div class="form-item">
        <label class="form-label">项目状态<span class="req">*</span></label>
        <select v-model="form.status" class="select">
          <option value="not_started">未开始</option>
          <option value="active">进行中</option>
          <option value="completed">已完成（归档）</option>
          <option value="paused">暂缓（归档）</option>
        </select>
        <div class="form-tip">
          设为「已完成」或「暂缓」即归档；仅「进行中」项目会自动加入新会议议程。
        </div>
      </div>

      <div class="form-item" style="margin-bottom: 0">
        <label class="form-label">风险与需协调</label>
        <textarea
          v-model="form.risk"
          class="textarea"
          :class="{ 'input-error': errors.risk }"
          maxlength="300"
          placeholder="需要协调或决策的事项（选填）"
          @input="errors.risk = ''"
        />
        <div class="flex justify-between items-center">
          <div class="form-error" :class="{ show: Boolean(errors.risk) }">{{ errors.risk }}</div>
          <div class="form-tip" style="margin-left: auto">{{ form.risk.trim().length }}/300</div>
        </div>
      </div>
    </form>

    <template #footer>
      <button type="button" class="btn" :disabled="saving" @click="emit('close')">取消</button>
      <button type="button" class="btn btn-primary" :disabled="saving || refreshingConflict" @click="handleSave">
        {{ saving ? '保存中…' : '保存' }}
      </button>
    </template>
  </AppDrawer>

  <AppModal
    :open="interceptModal.open"
    title="无法直接移出跟进人"
    width="520px"
    @close="interceptModal.open = false"
  >
    <p class="t-sm t-2 mb-3">
      <b>{{ store.personName(interceptModal.personId) }}</b> 在本项目下仍有
      <b class="t-error t-num">{{ interceptModal.todos.length }}</b> 条未完成待办，请先转交或完成后再移出：
    </p>
    <div class="table-wrap intercept-table-wrap">
      <table class="table">
        <thead>
          <tr>
            <th>未完成待办标题</th>
            <th class="intercept-col-status">状态</th>
            <th class="intercept-col-date">截止日期</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="t in interceptTodosPagination.items.value" :key="t.id">
            <td>{{ t.title }}</td>
            <td>
              <span class="tag" :class="todoStatusMeta(t).cls">
                {{ todoStatusMeta(t).label }}
              </span>
            </td>
            <td class="t-num t-sm">{{ t.end_date || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <CompactPagination
      v-model:page="interceptTodosPagination.page.value"
      :page-size="interceptTodosPagination.pageSize.value"
      :total="interceptTodosPagination.total.value"
      unit="条"
      compact
      class="mt-2"
    />
    <template #footer>
      <button type="button" class="btn btn-primary" @click="interceptModal.open = false">知道了</button>
    </template>
  </AppModal>
</template>

<style scoped>
.group-field { min-inline-size: 0; padding: 0; border: 0; }
.drawer-conflict-box {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  font-size: var(--fs-xs);
}
.group-field legend { padding: 0; }
.group-types { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 13rem), 1fr)); gap: var(--sp-2); }
.group-types + .select { margin-top: var(--sp-2); }
.group-type {
  display: flex; align-items: center; gap: var(--sp-2); padding: var(--sp-3);
  border: 1px solid var(--border); border-radius: var(--radius); cursor: pointer;
}
.group-type input { flex: none; accent-color: var(--primary); }
.group-type:hover { border-color: var(--primary-border); }
.group-type.chosen { border-color: var(--primary); background: var(--primary-bg); }
.group-type:focus-within { outline: 2px solid var(--primary); outline-offset: 2px; }
.group-type-copy { display: grid; gap: var(--sp-1); min-width: 0; }
.group-type strong { font-size: var(--fs-body); font-weight: 600; color: var(--text-1); }
.group-type small { font-size: var(--fs-xs); color: var(--text-2); }
.group-type-title { display: flex; align-items: center; flex-wrap: wrap; gap: var(--sp-2); }
.event-type { border-inline-start: 3px solid var(--primary-active); }
.reporter-row,
.system-id-row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  align-items: center;
}
.reporter-select,
.system-id-input {
  flex: 1 1 200px;
  min-width: 0;
}
.follower-chip-readonly {
  opacity: 0.88;
}
.sre-create-tip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}
.sre-create-tip-warn {
  color: var(--warning-text);
}
.followers-hd {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: var(--sp-2);
}
.followers-hd-ops {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
}
.follower-quick-btn {
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--primary);
  border-radius: var(--radius-sm);
  padding: 2px 8px;
  font-size: var(--fs-xs);
  line-height: 1.4;
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease, color 0.14s ease;
}
.follower-quick-btn:hover:not(:disabled) {
  border-color: var(--primary);
  background: var(--primary-bg);
}
.follower-quick-btn:disabled {
  color: var(--text-4);
  background: var(--fill-muted);
  cursor: not-allowed;
}
.follower-search-input {
  width: 100%;
  min-height: 36px;
  height: 36px;
  font-size: var(--fs-sm);
}
.follower-picker-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  max-height: 230px;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
  align-content: start;
  padding: var(--sp-2);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-page);
}
.follower-option {
  height: 38px;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  color: var(--text-1);
  font-size: var(--fs-sm);
  cursor: pointer;
  user-select: none;
  transition:
    border-color 0.14s ease,
    background-color 0.14s ease,
    color 0.14s ease,
    box-shadow 0.14s ease;
}
.follower-option input[type='checkbox'] {
  margin: 0;
  width: 15px;
  height: 15px;
  flex-shrink: 0;
  accent-color: var(--primary);
  cursor: pointer;
}
.follower-option:hover {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--info-text);
}
.follower-option.checked,
.follower-option:has(:checked) {
  background: var(--primary-bg);
  border-color: var(--primary);
  color: var(--primary);
  font-weight: 500;
}
.follower-option:focus-within {
  outline: 2px solid var(--primary);
  outline-offset: 1px;
}
.follower-empty {
  grid-column: 1 / -1;
  padding: var(--sp-3);
  text-align: center;
}
.selected-followers-sec {
  margin-top: var(--sp-2);
}
.selected-followers-lbl {
  display: block;
}
.selected-follower-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: 84px;
  overflow-y: auto;
  overscroll-behavior: contain;
  margin-top: 6px;
}
.follower-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 9px;
  border: 1px solid var(--primary-border);
  border-radius: var(--radius);
  background: var(--primary-bg);
  color: var(--info-text);
  font-size: var(--fs-xs);
  line-height: 1.3;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}
.follower-pill:hover:not(.is-readonly) {
  background: var(--bg-card);
  border-color: var(--primary);
  color: var(--primary);
}
.follower-pill.is-readonly {
  border-color: var(--border);
  background: var(--fill-muted);
  color: var(--text-2);
  cursor: default;
  opacity: 0.9;
}
.follower-pill-x {
  font-size: var(--fs-sm);
  line-height: 1;
  font-weight: 600;
}
.follower-chip {
  gap: 4px;
}
.follower-chip-remove {
  cursor: pointer;
  font-weight: 600;
}
@media (max-width: 560px) {
  .follower-picker-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.form-two-col {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-4);
}
.form-two-col > .form-item {
  flex: 1 1 200px;
  min-width: 0;
}
.intercept-table-wrap {
  max-height: clamp(240px, 28dvh, 360px);
  border: 1px solid var(--border);
  border-radius: var(--radius);
}
.intercept-col-status {
  width: clamp(92px, 6.2em, 132px);
}
.intercept-col-date {
  width: clamp(110px, 7.5em, 156px);
}
</style>
