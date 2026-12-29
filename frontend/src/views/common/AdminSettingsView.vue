<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { api, ApiError, apiRequest } from '@/api/client'
import type {
  AuditEntry,
  BusinessRole,
  Group,
  Person,
  Project,
  SystemRole,
  SystemStatusItem,
  SystemStatusItemState,
  SystemStatusMetric,
  SystemStatusResponse,
  Todo
} from '@/api/types'
import AppModal from '@/components/AppModal.vue'
import JiraStatus from '@/components/JiraStatus.vue'
import JiraVerificationAction from '@/components/JiraVerificationAction.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import PeopleExcelImport from './PeopleExcelImport.vue'
import AssistantSettingsPanel from './AssistantSettingsPanel.vue'
import WritingNotice from '@/components/WritingNotice.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import { effectiveRoleOf, useAppStore } from '@/stores/app'
import {
  formatDateTime,
  isReservedAdminAccount,
  isValidDomainAccount,
  jiraReadFailed,
  priorityLabel,
  priorityTagClass,
  roleLabel,
  shortDate,
  syncStateMeta
} from '@/utils/format'
import { isTodoJiraRetryable, needsVerification } from '@/utils/jiraActions'

const store = useAppStore()
const route = useRoute()
const router = useRouter()

type SettingsTab = 'people' | 'groups' | 'jira' | 'status' | 'model' | 'assistant'

function parseSettingsTab(raw: unknown): SettingsTab {
  const val = Array.isArray(raw) ? raw[0] : raw
  if (val === 'model' || val === 'assistant') return store.isManager.value ? val : 'status'
  if (val === 'groups' || val === 'jira' || val === 'status') return val
  return 'people'
}

// Let the editor's navigation guard run before unmounting a tab with unsaved changes.
const activeTab = computed(() => parseSettingsTab(route.query.tab))

function switchTab(nextTab: SettingsTab) {
  const nextQuery = { ...route.query }
  if (nextTab === 'people') {
    delete nextQuery.tab
  } else {
    nextQuery.tab = nextTab
  }
  const currentQueryTab = Array.isArray(route.query.tab) ? route.query.tab[0] : route.query.tab
  const desiredQueryTab = nextTab === 'people' ? undefined : nextTab
  if (currentQueryTab !== desiredQueryTab) {
    void router.replace({ query: nextQuery }).catch(() => {})
  }
}

const overviewReady = ref(false)
let overviewSequence = 0

const projects = ref<Project[]>([])
const allTodos = ref<Todo[]>([])
const busy = ref(false)

const projectMap = computed(() => {
  const map = new Map<number, Project>()
  for (const p of projects.value) map.set(p.id, p)
  return map
})

// ==================== 1. 人员管理 ====================
const peopleKw = ref('')
const roleFilter = ref<'' | SystemRole>('')

const pendingCount = computed(() => store.pendingPeople.value.length)
const activeCount = computed(() => store.activePeople.value.length)

const filteredPeople = computed(() => {
  const kw = peopleKw.value.trim().toLowerCase()
  const role = roleFilter.value
  const list = store.state.people.slice().sort((a, b) => {
    const aPending = a.role === 'pending' ? 0 : 1
    const bPending = b.role === 'pending' ? 0 : 1
    if (aPending !== bPending) return aPending - bPending
    if (a.active !== b.active) return a.active ? -1 : 1
    return a.id.localeCompare(b.id)
  })
  return list.filter((p) => {
    const effRole = effectiveRoleOf(p)
    if (role && effRole !== role) return false
    if (!kw) return true
    return (
      p.id.toLowerCase().includes(kw) ||
      (p.name || '').toLowerCase().includes(kw) ||
      (p.dept || '').toLowerCase().includes(kw) ||
      (p.email || '').toLowerCase().includes(kw) ||
      roleLabel(effRole).toLowerCase().includes(kw)
    )
  })
})

const peoplePagination = useClientPagination(filteredPeople, 20)

watch([peopleKw, roleFilter], () => {
  peoplePagination.resetPage()
})

function isSelf(p: Pick<Person, 'id'>): boolean {
  return store.state.user?.id === p.id
}

function isReservedAdmin(p: Pick<Person, 'id'>): boolean {
  return isReservedAdminAccount(p.id)
}

function findExistingPerson(id: string): Person | undefined {
  const target = id.trim().toLowerCase()
  if (!target) return undefined
  return store.state.people.find((p) => p.id.toLowerCase() === target)
}

function togglePendingFilter() {
  roleFilter.value = roleFilter.value === 'pending' ? '' : 'pending'
}

function roleTagClass(role: SystemRole): string {
  switch (role) {
    case 'pending':
      return 'tag-warning'
    case 'admin':
    case 'sre':
      return 'tag-processing'
    default:
      return 'tag-default'
  }
}

function roleReadonlyTitle(p: Person): string {
  if (isReservedAdmin(p)) return '内置 admin 仅在管理主机维护'
  if (isSelf(p)) return '请保留当前账号的角色和启用状态'
  if (store.isSre.value) {
    return effectiveRoleOf(p) === 'member'
      ? '系统 SRE 仅可维护普通成员信息，不可授予或调整系统 SRE 角色'
      : '系统 SRE 不可编辑现有系统 SRE 或内置 admin 账号'
  }
  return ''
}

function editDisabledTitle(p: Person): string {
  if (isReservedAdmin(p)) return '内置 admin 仅在管理主机维护'
  if (store.isSre.value) {
    return '系统 SRE 仅可开通待开通账号或维护普通成员，不可编辑现有系统 SRE 或内置 admin 账号'
  }
  return '当前无权编辑该账号'
}

async function handleRoleChange(person: Person, event: Event) {
  const selectEl = event.target as HTMLSelectElement
  const currentRole = effectiveRoleOf(person)
  if (busy.value) {
    selectEl.value = currentRole
    return
  }
  const nextRole = selectEl.value as BusinessRole
  if (nextRole === currentRole) return

  if (isReservedAdmin(person)) {
    selectEl.value = currentRole
    store.toast('内置 admin 仅在管理主机维护', 'error')
    return
  }
  if (!store.canAssignSreRole.value || person.role === 'pending') {
    selectEl.value = currentRole
    return
  }
  if (nextRole !== 'sre' && nextRole !== 'member') {
    selectEl.value = currentRole
    store.toast('可分配的角色为系统 SRE 或普通成员', 'error')
    return
  }
  if (isSelf(person) && nextRole !== currentRole) {
    selectEl.value = currentRole
    store.toast('请保留当前账号的角色和启用状态', 'error')
    return
  }

  busy.value = true
  try {
    await api.updatePerson(person.id, { role: nextRole })
    await store.refreshCatalog()
    store.emitLiveSync('catalog')
    store.toast(`已将 ${person.name} 的角色更新为 ${roleLabel(nextRole)}`, 'success')
  } catch (err) {
    selectEl.value = currentRole
    store.notifyError(err, '修改角色失败')
  } finally {
    busy.value = false
  }
}

// 编辑 / 开通单人信息弹窗
const editPersonOpen = ref(false)
const editPersonTarget = ref<Person | null>(null)
const editPersonName = ref('')
const editPersonDept = ref('')
const editPersonEmail = ref('')
const editPersonMobile = ref('')
const editPersonRole = ref<BusinessRole | ''>('')
const editPersonErr = ref('')
const editPersonNotice = ref('')
const editPersonConflict = ref(false)

const isActivatingPending = computed(() => editPersonTarget.value?.role === 'pending')

function openEditPerson(p: Person) {
  if (busy.value || isReservedAdmin(p) || !store.canEditPerson(p)) return
  editPersonTarget.value = p
  editPersonName.value = p.name
  editPersonDept.value = p.dept || ''
  editPersonEmail.value = p.email || ''
  editPersonMobile.value = p.mobile || ''
  const effRole = effectiveRoleOf(p)
  editPersonRole.value = store.isSre.value
    ? 'member'
    : p.role === 'pending'
      ? ''
      : effRole === 'sre'
        ? 'sre'
        : 'member'
  editPersonErr.value = ''
  editPersonNotice.value = ''
  editPersonConflict.value = false
  editPersonOpen.value = true
}

async function refreshEditPersonConflict() {
  const target = editPersonTarget.value
  if (!target || busy.value) return
  busy.value = true
  editPersonErr.value = ''
  editPersonNotice.value = ''
  try {
    await store.refreshCatalog()
    const latest = store.personOf(target.id)
    if (!latest) {
      editPersonOpen.value = false
      store.toast('未找到该人员最新资料，请刷新列表后重试', 'info')
      return
    }
    editPersonTarget.value = latest
    editPersonConflict.value = false
    editPersonNotice.value = `已同步最新资料（当前服务器手机号：${latest.mobile || '未填写'}，当前输入草稿已保留），核对后可再次点击保存。`
  } catch (err) {
    store.notifyError(err, '刷新人员最新资料失败')
  } finally {
    busy.value = false
  }
}

async function saveEditPerson() {
  if (busy.value) return
  const target = editPersonTarget.value
  if (!target) return
  editPersonErr.value = ''
  editPersonNotice.value = ''
  editPersonConflict.value = false
  if (isReservedAdmin(target)) {
    editPersonErr.value = '内置 admin 仅在管理主机维护'
    return
  }
  if (!store.canEditPerson(target)) {
    editPersonErr.value = '当前无权编辑该账号'
    return
  }

  const name = editPersonName.value.trim()
  const dept = editPersonDept.value.trim()
  const email = editPersonEmail.value.trim()
  const chosenRole = store.isSre.value ? 'member' : editPersonRole.value

  if (!name) {
    editPersonErr.value = '请输入姓名'
    return
  }
  if (name.length > 150) {
    editPersonErr.value = '姓名不超过 150 个字符'
    return
  }
  if (dept.length > 30) {
    editPersonErr.value = '部门不超过 30 个字符'
    return
  }
  if (email && (email.length > 64 || !email.includes('@'))) {
    editPersonErr.value = '邮箱格式不正确或超过 64 个字符'
    return
  }
  if (!chosenRole) {
    editPersonErr.value = '请为该人员明确选择系统角色'
    return
  }
  if (chosenRole !== 'sre' && chosenRole !== 'member') {
    editPersonErr.value = '可分配的角色为系统 SRE 或普通成员'
    return
  }
  if (isSelf(target) && chosenRole !== effectiveRoleOf(target)) {
    editPersonErr.value = '请保留当前账号的角色和启用状态'
    return
  }

  busy.value = true
  try {
    const patch: {
      name: string
      dept: string
      email: string
      role: SystemRole
      active?: boolean
      mobile?: string
      previous_mobile?: string
    } = {
      name,
      dept,
      email,
      role: chosenRole
    }
    if (editPersonMobile.value.trim() !== (target.mobile || '')) {
      patch.mobile = editPersonMobile.value.trim()
      patch.previous_mobile = target.mobile || ''
    }
    if (target.role === 'pending') {
      patch.active = true
    }
    await apiRequest<Person>(`/api/people/${encodeURIComponent(target.id)}`, {
      method: 'PATCH',
      body: patch
    })
    await store.refreshCatalog()
    store.emitLiveSync('catalog')
    editPersonOpen.value = false
    store.toast(
      target.role === 'pending'
        ? `已为 ${name} 开通「${roleLabel(chosenRole)}」权限`
        : '人员信息已保存',
      'success'
    )
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      editPersonConflict.value = true
      editPersonErr.value = err.message || '人员信息已被他人修改，请先刷新最新资料后再提交（已保留当前草稿）'
      await store.refreshCatalog()
      store.emitLiveSync('catalog')
    } else {
      store.notifyError(err, target.role === 'pending' ? '开通人员权限失败' : '保存人员信息失败')
    }
  } finally {
    busy.value = false
  }
}

// 新增 / 批量导入人员弹窗
const importModalOpen = ref(false)
type ImportMode = 'excel' | 'single' | 'batch'
const importMode = ref<ImportMode>('excel')
const excelPanel = ref<InstanceType<typeof PeopleExcelImport> | null>(null)
const importBusy = computed(() => busy.value || Boolean(excelPanel.value?.committing))

// 单人添加字段
const singleId = ref('')
const singleName = ref('')
const singleDept = ref('')
const singleEmail = ref('')
const singleMobile = ref('')
const singleRole = ref<BusinessRole | ''>('')
const singleError = ref('')

const singleExistingPerson = computed(() => findExistingPerson(singleId.value))
const singleNeedsRole = computed(
  () => !singleExistingPerson.value || singleExistingPerson.value.role === 'pending'
)

// 批量导入字段
const batchText = ref('')
const batchError = ref('')

function openImportModal(mode: ImportMode) {
  importMode.value = mode
  singleId.value = ''
  singleName.value = ''
  singleDept.value = ''
  singleEmail.value = ''
  singleMobile.value = ''
  singleRole.value = store.isSre.value ? 'member' : ''
  singleError.value = ''
  batchText.value = ''
  batchError.value = ''
  batchPreviewPagination.resetPage()
  importModalOpen.value = true
}

function normalizeRoleToken(raw: string | undefined): BusinessRole | '' | null {
  if (!raw || !raw.trim()) return ''
  const t = raw.trim().toLowerCase()
  if (t === 'member' || t === '普通成员' || t === '业务成员' || t === '成员') return 'member'
  if (t === 'sre' || t === '系统sre' || t === '系统 sre') return 'sre'
  return null
}

interface ParsedImportRow {
  lineNo: number
  id: string
  name: string
  parsedRole: BusinessRole | '' | null
  effectiveRole: SystemRole | ''
  existingRole?: SystemRole
  actionLabel: '新增' | '开通' | '更新'
  preserveRole: boolean
  dept: string
  email: string
  mobile: string
  error?: string
}

const parsedBatchRows = computed<ParsedImportRow[]>(() => {
  const lines = batchText.value.split(/\r?\n/)
  const out: ParsedImportRow[] = []
  const seen = new Set<string>()
  const isSreActor = store.isSre.value

  lines.forEach((rawLine, idx) => {
    const trimmed = rawLine.trim()
    if (!trimmed) return
    const parts = trimmed.split(/[,，\t]/).map((s) => s.trim())
    const id = parts[0] || ''
    const name = parts[1] || ''
    const roleStr = parts[2]
    const dept = parts[3] || ''
    const email = parts[4] || ''
    const mobile = parts[5] || ''
    const parsedRole = normalizeRoleToken(roleStr)
    const existing = findExistingPerson(id)
    const existingEffRole = existing ? effectiveRoleOf(existing) : undefined
    const isAssigning = !existing || existing.role === 'pending'
    const actionLabel: '新增' | '开通' | '更新' = !existing
      ? '新增'
      : existing.role === 'pending'
        ? '开通'
        : '更新'

    let preserveRole = false
    let effectiveRole: SystemRole | '' = ''
    if (isSreActor) {
      effectiveRole = 'member'
    } else if (parsedRole) {
      effectiveRole = parsedRole
    } else if (existing && existingEffRole && existing.role !== 'pending') {
      effectiveRole = existingEffRole
      preserveRole = true
    }

    let error: string | undefined
    if (!id || !name) {
      error = '格式应为：账号,姓名,角色,部门,邮箱,手机号（部门、邮箱和手机号可选）'
    } else if (!isValidDomainAccount(id)) {
      error = '域账号须以字母或数字开头，支持字母、数字、. _ - 及中间空格，最长 128 位'
    } else if (isReservedAdminAccount(id)) {
      error = '内置 admin 账号禁止在人员管理或导入中修改'
    } else if (name.length > 150) {
      error = '姓名不超过 150 字'
    } else if (dept.length > 30) {
      error = '部门不超过 30 字'
    } else if (email && (email.length > 64 || !email.includes('@'))) {
      error = `邮箱格式不正确「${email}」`
    } else if (mobile && !/^\+?[0-9]{7,15}$/.test(mobile)) {
      error = '手机号格式不正确'
    } else if (parsedRole === null) {
      error = `可分配的角色为系统 SRE 或普通成员（无效角色「${roleStr}」）`
    } else if (seen.has(id.toLowerCase())) {
      error = `清单中重复的账号「${id}」（忽略大小写）`
    } else if (isSreActor) {
      if (existing && existingEffRole !== 'member' && existingEffRole !== 'pending') {
        error = `已有账号为${roleLabel(existingEffRole)}，系统 SRE 仅可维护待开通或普通成员账号`
      } else if (parsedRole && parsedRole !== 'member') {
        error = '系统 SRE 仅可分配普通成员（member），不可授予系统 SRE'
      }
    } else {
      if (isAssigning && !parsedRole) {
        error = '新人员或待开通人员必须指定角色（系统 SRE 或普通成员）'
      } else if (existing && isSelf(existing) && parsedRole && parsedRole !== existingEffRole) {
        error = '请保留当前账号的角色和启用状态'
      }
    }

    if (id) seen.add(id.toLowerCase())
    out.push({
      lineNo: idx + 1,
      id,
      name,
      parsedRole,
      effectiveRole,
      existingRole: existingEffRole,
      actionLabel,
      preserveRole,
      dept,
      email,
      mobile,
      error
    })
  })

  return out
})

const batchPreviewPagination = useClientPagination(parsedBatchRows, 10)

async function submitImport() {
  if (importBusy.value) return
  if (importMode.value === 'excel') {
    await excelPanel.value?.commit()
    return
  }
  if (importMode.value === 'single') {
    const id = singleId.value.trim()
    const name = singleName.value.trim()
    const dept = singleDept.value.trim()
    const email = singleEmail.value.trim()
    singleError.value = ''

    if (!id) {
      singleError.value = '请输入域账号'
      return
    }
    if (!isValidDomainAccount(id)) {
      singleError.value =
        '域账号须以字母或数字开头，支持字母、数字、. _ - 及中间空格，最长 128 位'
      return
    }
    if (isReservedAdminAccount(id)) {
      singleError.value = '内置 admin 账号禁止在人员管理或导入中修改'
      return
    }
    if (!name) {
      singleError.value = '请输入姓名'
      return
    }
    if (name.length > 150) {
      singleError.value = '姓名不超过 150 个字符'
      return
    }
    if (dept.length > 30) {
      singleError.value = '部门不超过 30 个字符'
      return
    }
    if (email && (email.length > 64 || !email.includes('@'))) {
      singleError.value = '邮箱格式不正确或超过 64 个字符'
      return
    }

    const existing = findExistingPerson(id)
    const existingEffRole = existing ? effectiveRoleOf(existing) : undefined
    const isAssigning = !existing || existing.role === 'pending'
    const chosenRole = store.isSre.value ? 'member' : singleRole.value

    if (store.isSre.value) {
      if (existing && existingEffRole !== 'member' && existingEffRole !== 'pending') {
        singleError.value = `账号「${existing.id}」当前为${roleLabel(existingEffRole)}，系统 SRE 仅可开通待开通账号或维护普通成员`
        return
      }
    } else {
      if (chosenRole && chosenRole !== 'sre' && chosenRole !== 'member') {
        singleError.value = '可分配的角色为系统 SRE 或普通成员'
        return
      }
      if (isAssigning && !chosenRole) {
        singleError.value = '请为新人员或待开通人员明确选择系统角色'
        return
      }
      if (existing && isSelf(existing) && chosenRole && chosenRole !== existingEffRole) {
        singleError.value = '请保留当前账号的角色和启用状态'
        return
      }
    }

    const payload: {
      id: string
      name: string
      role?: SystemRole
      active?: boolean
      dept?: string
      email?: string
      mobile?: string
    } = {
      id,
      name,
      active: true
    }
    if (store.isSre.value) {
      payload.role = 'member'
    } else if (chosenRole) {
      payload.role = chosenRole
    }
    if (dept || !existing) payload.dept = dept
    if (email || !existing) payload.email = email
    if (singleMobile.value.trim()) payload.mobile = singleMobile.value.trim()

    busy.value = true
    try {
      await api.importPeople([payload])
      await store.refreshCatalog()
      store.emitLiveSync('catalog')
      importModalOpen.value = false
      store.toast(`人员 ${name} (${id}) 已保存`, 'success')
    } catch (err) {
      store.notifyError(err, '保存人员失败')
    } finally {
      busy.value = false
    }
    return
  }

  // Batch mode
  batchError.value = ''
  const rows = parsedBatchRows.value
  if (!rows.length) {
    batchError.value = '请至少粘贴一行人员数据（格式：账号,姓名,角色,部门,邮箱,手机号）'
    return
  }
  const invalidIdx = rows.findIndex((r) => r.error)
  if (invalidIdx >= 0) {
    const invalid = rows[invalidIdx]!
    batchPreviewPagination.goToIndex(invalidIdx)
    batchError.value = `第 ${invalid.lineNo} 行有误：${invalid.error}`
    return
  }

  busy.value = true
  try {
    await api.importPeople(
      rows.map((r) => {
        const item: {
          id: string
          name: string
          role?: SystemRole
          dept?: string
          email?: string
          mobile?: string
          active?: boolean
        } = {
          id: r.id,
          name: r.name,
          active: true
        }
        if (store.isSre.value) {
          item.role = 'member'
        } else if (r.parsedRole) {
          item.role = r.parsedRole
        }
        if (r.dept) item.dept = r.dept
        if (r.email) item.email = r.email
        if (r.mobile) item.mobile = r.mobile
        return item
      })
    )
    await store.refreshCatalog()
    store.emitLiveSync('catalog')
    importModalOpen.value = false
    store.toast(`成功导入/更新 ${rows.length} 名人员`, 'success')
  } catch (err) {
    store.notifyError(err, '批量导入人员失败')
  } finally {
    busy.value = false
  }
}

// 启用 / 停用与未完成待办转交拦截
const confirmDisablePerson = ref<Person | null>(null)
const transferModalOpen = ref(false)
const transferTargetPerson = ref<Person | null>(null)
const transferTodos = ref<Todo[]>([])
const transferPagination = useClientPagination(transferTodos, 10)
const transferBatchAssignee = ref('')
const transferRowAssignees = ref<Record<number, string>>({})

const transferCandidates = computed(() => {
  const excludeId = transferTargetPerson.value?.id
  return store.selectableActivePeople.value.filter((p) => p.id !== excludeId)
})

function canManageTransferTodo(
  todo: Pick<Todo, 'project_id'>,
  map: Map<number, Project> = projectMap.value
): boolean {
  if (store.isDedicatedAdmin.value) return true
  if (!store.isManager.value) return false
  const proj = map.get(todo.project_id)
  return Boolean(proj && store.canManageProject(proj))
}

const blockedTransferTodos = computed(() =>
  transferTodos.value.filter((t) => !canManageTransferTodo(t))
)

const blockedTransferProjects = computed(() => {
  const seen = new Map<
    number,
    { id: number; name: string; reporterName: string; count: number }
  >()
  for (const t of blockedTransferTodos.value) {
    const existing = seen.get(t.project_id)
    if (existing) {
      existing.count += 1
      continue
    }
    const proj = projectMap.value.get(t.project_id)
    seen.set(t.project_id, {
      id: t.project_id,
      name: proj?.name || `项目 #${t.project_id}`,
      reporterName: proj?.reporter ? store.personName(proj.reporter) : '—',
      count: 1
    })
  }
  return Array.from(seen.values())
})

const jiraLinkedTransferTodos = computed(() =>
  transferTodos.value.filter((t) => Boolean(t.jira_key))
)

const canConfirmTransfer = computed(() => {
  if (!transferTodos.value.length) return false
  if (!transferCandidates.value.length) return false
  if (!store.isManager.value) return false
  if (blockedTransferTodos.value.length > 0) return false
  return transferTodos.value.every((t) => Boolean(transferRowAssignees.value[t.id]))
})

function applyBatchTransferAssignee(username: string) {
  transferBatchAssignee.value = username
  if (!username || !store.isManager.value || blockedTransferTodos.value.length > 0) return
  const next: Record<number, string> = { ...transferRowAssignees.value }
  for (const t of transferTodos.value) {
    if (!canManageTransferTodo(t)) continue
    next[t.id] = username
  }
  transferRowAssignees.value = next
}

async function handleEnablePerson(p: Person) {
  if (busy.value || isReservedAdmin(p) || !store.canEditPerson(p) || p.role === 'pending') return
  busy.value = true
  try {
    await api.updatePerson(p.id, { active: true })
    await store.refreshCatalog()
    store.emitLiveSync('catalog')
    store.toast(`已启用 ${p.name}`, 'success')
  } catch (err) {
    store.notifyError(err, '启用人员失败')
  } finally {
    busy.value = false
  }
}

async function requestDisablePerson(p: Person) {
  if (busy.value) return
  if (isReservedAdmin(p)) {
    store.toast('内置 admin 仅在管理主机维护', 'error')
    return
  }
  if (!store.canEditPerson(p) || p.role === 'pending') return
  if (isSelf(p)) {
    store.toast('请保留当前账号的角色和启用状态', 'error')
    return
  }

  busy.value = true
  try {
    const [personTodos, projList, check] = await Promise.all([
      api.listTodos({ assignee: p.id }),
      api.listProjects(),
      api.checkPersonDisable(p.id)
    ])
    if (check.pending_remediation) {
      store.toast('请先在事件项目中转交未完成的整改待办，再停用该人员', 'error')
      return
    }
    projects.value = Array.isArray(projList) ? projList : []
    const openList = (Array.isArray(personTodos) ? personTodos : []).filter(
      (t) => t.status !== 'done'
    )

    if (openList.length === 0) {
      confirmDisablePerson.value = p
      return
    }

    // Has unfinished todos -> intercept and show transfer modal!
    transferTargetPerson.value = p
    transferTodos.value = openList
    const candidates = store.selectableActivePeople.value.filter((x) => x.id !== p.id)
    const pMap = new Map<number, Project>()
    for (const pr of projects.value) pMap.set(pr.id, pr)

    transferBatchAssignee.value = candidates[0]?.id || ''

    const map: Record<number, string> = {}
    for (const t of openList) {
      if (!canManageTransferTodo(t, pMap)) {
        map[t.id] = ''
        continue
      }
      const proj = pMap.get(t.project_id)
      // Prefer an existing active follower of the same project if available
      const followerCandidate = proj?.followers?.find(
        (fid) => fid !== p.id && candidates.some((c) => c.id === fid)
      )
      map[t.id] = followerCandidate || candidates[0]?.id || ''
    }
    transferRowAssignees.value = map
    transferPagination.resetPage()
    transferModalOpen.value = true
  } catch (err) {
    store.notifyError(err, '检查人员待办状态失败')
  } finally {
    busy.value = false
  }
}

async function executeDirectDisable() {
  if (busy.value) return
  const target = confirmDisablePerson.value
  if (!target || isReservedAdmin(target) || !store.canEditPerson(target)) return
  busy.value = true
  try {
    await api.updatePerson(target.id, { active: false })
    await store.refreshCatalog()
    store.emitLiveSync('catalog')
    confirmDisablePerson.value = null
    store.toast(`已停用 ${target.name}`, 'success')
  } catch (err) {
    store.notifyError(err, '停用人员失败')
  } finally {
    busy.value = false
  }
}

async function executeTransferAndDisable() {
  if (busy.value) return
  const target = transferTargetPerson.value
  if (!target || isReservedAdmin(target) || !store.canEditPerson(target) || !canConfirmTransfer.value) return

  busy.value = true
  try {
    const transfers = transferTodos.value.map(({ id, version }) => ({
      id, version, assignee: transferRowAssignees.value[id] || ''
    }))
    await api.updatePerson(target.id, { active: false, transfers })
    transferModalOpen.value = false
    transferTargetPerson.value = null
    store.emitLiveSync('todo')
    store.emitLiveSync('project')
    store.emitLiveSync('catalog')
    store.toast(`已转交 ${transfers.length} 条待办并停用 ${target.name}`, 'success')
    await store.refreshCatalog()
    await refreshOverviewStats()
  } catch (err) {
    if (transferModalOpen.value) {
      transferModalOpen.value = false
      transferTargetPerson.value = null
      store.notifyError(err, '转交与停用未完成，请重新发起停用')
    } else {
      store.notifyError(err, '已停用，请刷新人员列表')
    }
  } finally {
    busy.value = false
  }
}

function projectNameById(projectId: number): string {
  return projectMap.value.get(projectId)?.name || `项目 #${projectId}`
}

// ==================== 2. 项目分组 ====================
const sortedGroups = computed(() =>
  store.state.groups
    .slice()
    .sort((a, b) => a.order - b.order || a.id - b.id)
)

const groupsPagination = useClientPagination(sortedGroups, 15)

const activeProjectCountByGroup = computed(() => {
  const map = new Map<number, number>()
  for (const p of projects.value) {
    if (p.status === 'active' && p.group_id !== null && p.group_id !== undefined) {
      map.set(p.group_id, (map.get(p.group_id) || 0) + 1)
    }
  }
  return map
})

const groupModalOpen = ref(false)
const editingGroup = ref<Group | null>(null)
const groupNameInput = ref('')
const groupError = ref('')

function openCreateGroup() {
  if (!store.canManageGroups.value) return
  editingGroup.value = null
  groupNameInput.value = ''
  groupError.value = ''
  groupModalOpen.value = true
}

function openRenameGroup(g: Group) {
  if (!store.canManageGroups.value) return
  if (g.kind === 'events') {
    store.toast('系统预设事件分组不可重命名', 'info')
    return
  }
  editingGroup.value = g
  groupNameInput.value = g.name
  groupError.value = ''
  groupModalOpen.value = true
}

async function saveGroupModal() {
  if (busy.value || !store.canManageGroups.value) return
  const name = groupNameInput.value.trim()
  groupError.value = ''
  if (!name) {
    groupError.value = '请输入分组名称'
    return
  }
  if (name.length > 60) {
    groupError.value = '分组名称不超过 60 个字符'
    return
  }
  const dup = store.state.groups.find(
    (g) => g.name === name && g.id !== editingGroup.value?.id
  )
  if (dup) {
    groupError.value = '该分组名称已存在'
    return
  }

  busy.value = true
  try {
    if (editingGroup.value) {
      await api.updateGroup(editingGroup.value.id, { name })
      store.toast('分组已重命名', 'success')
    } else {
      const maxOrder = sortedGroups.value.reduce((acc, g) => Math.max(acc, g.order), 0)
      await api.createGroup({ name, order: maxOrder + 1, active: true })
      store.toast('已新增项目分组', 'success')
    }
    await store.refreshCatalog()
    store.emitLiveSync('catalog')
    groupModalOpen.value = false
  } catch (err) {
    store.notifyError(err, '保存分组失败')
  } finally {
    busy.value = false
  }
}

async function moveGroup(idx: number, delta: -1 | 1) {
  if (busy.value || !store.canManageGroups.value) return
  const list = sortedGroups.value.slice()
  const targetIdx = idx + delta
  if (targetIdx < 0 || targetIdx >= list.length) return

  const tmp = list[idx]!
  list[idx] = list[targetIdx]!
  list[targetIdx] = tmp

  busy.value = true
  try {
    // Normalize sequential order 1..N so ties never block reordering
    for (let i = 0; i < list.length; i++) {
      const desiredOrder = i + 1
      const g = list[i]!
      if (g.order !== desiredOrder) {
        await api.updateGroup(g.id, { order: desiredOrder })
      }
    }
    await store.refreshCatalog()
    groupsPagination.goToIndex(targetIdx)
    store.emitLiveSync('catalog')
    store.toast('分组顺序已更新，会议议程默认排序同步生效', 'success')
  } catch (err) {
    store.notifyError(err, '调整分组顺序失败')
  } finally {
    busy.value = false
  }
}

async function toggleGroupActive(g: Group) {
  if (busy.value || !store.canManageGroups.value) return
  if (g.kind === 'events') {
    store.toast('系统预设事件分组不可停用', 'info')
    return
  }
  busy.value = true
  try {
    await api.updateGroup(g.id, { active: !g.active })
    await store.refreshCatalog()
    store.emitLiveSync('catalog')
    store.toast(g.active ? `分组「${g.name}」已停用` : `分组「${g.name}」已启用`, 'success')
  } catch (err) {
    store.notifyError(err, '更新分组状态失败')
  } finally {
    busy.value = false
  }
}

// ==================== 3. Jira 同步状态 ====================
const verificationLog = ref<AuditEntry[]>([])
const verificationRows = computed(() => verificationLog.value.map((entry) => {
  const data = entry.after && typeof entry.after === 'object' ? entry.after : {}
  const title = typeof data.title === 'string' ? data.title : '待办 #' + entry.object_id
  const result = data.resolution === 'link' && typeof data.jira_key === 'string'
    ? '已关联 ' + data.jira_key
    : data.resolution === 'resubmit' ? '确认未建单，已重新提交' : '请查看审计日志'
  return { id: entry.id, actor: entry.actor, at: entry.at, title, result }
}))
const verificationLogError = ref(false)
const verificationTodos = computed(() => allTodos.value.filter(needsVerification))
const verificationPages = useClientPagination(verificationTodos, 10)
let verificationTimer: ReturnType<typeof setTimeout> | undefined

async function onJiraVerified(projectId: number, queued: boolean) {
  store.emitLiveSync('todo', { projectId })
  if (queued) {
    if (verificationTimer !== undefined) clearTimeout(verificationTimer)
    verificationTimer = setTimeout(() => {
      verificationTimer = undefined
      if (activeTab.value === 'jira') void refreshOverviewStats(true)
    }, 3000)
  }
  await refreshOverviewStats(true)
}

const jiraStats = computed(() => {
  let synced = 0
  let readFailed = 0
  let pending = 0
  let failed = 0
  let unlinked = 0
  for (const t of allTodos.value) {
    if (jiraReadFailed(t)) readFailed++
    const st = t.sync_state || 'unlinked'
    if (needsVerification(t)) continue
    if (st === 'failed' || st === 'uncertain') failed += 1
    else if (st === 'queued' || st === 'running' || st === 'pending') pending += 1
    else if (t.jira_key || st === 'synced') synced += 1
    else unlinked += 1
  }
  return { synced, readFailed, pending, failed, unlinked }
})

const failedJiraTodos = computed(() =>
  allTodos.value.filter((t) => !needsVerification(t) &&
    (t.sync_state === 'failed' || t.sync_state === 'uncertain' || jiraReadFailed(t)))
)

const failedJiraPagination = useClientPagination(failedJiraTodos, 15)

function canRetryFailedTodo(t: Todo): boolean {
  return (
    store.canManageTodoJira(t, projectMap.value.get(t.project_id)) &&
    isTodoJiraRetryable(t)
  )
}

function retryDisabledTitle(t: Todo): string {
  if (jiraReadFailed(t)) return '已关联工单，查单失败无需重试建单'
  if (!isTodoJiraRetryable(t)) {
    return '生产 Jira 建单状态待核实，请勿重复重试'
  }
  return '仅可重试本人参与项目的 Jira 异常任务'
}

const retryableFailedJiraTodos = computed(() =>
  failedJiraTodos.value.filter((t) => canRetryFailedTodo(t))
)

const selectedFailedJiraIds = ref<Set<number>>(new Set())

watch(retryableFailedJiraTodos, (list) => {
  const valid = new Set(list.map((t) => t.id))
  const next = new Set<number>()
  selectedFailedJiraIds.value.forEach((id) => {
    if (valid.has(id)) next.add(id)
  })
  if (next.size !== selectedFailedJiraIds.value.size) {
    selectedFailedJiraIds.value = next
  }
})

const selectedRetryableJiraIds = computed(() =>
  retryableFailedJiraTodos.value
    .filter((t) => selectedFailedJiraIds.value.has(t.id))
    .map((t) => t.id)
)

const isAllRetryableJiraSelected = computed(
  () =>
    retryableFailedJiraTodos.value.length > 0 &&
    retryableFailedJiraTodos.value.every((t) => selectedFailedJiraIds.value.has(t.id))
)

const isPartiallyRetryableJiraSelected = computed(
  () =>
    selectedRetryableJiraIds.value.length > 0 &&
    selectedRetryableJiraIds.value.length < retryableFailedJiraTodos.value.length
)

function toggleSelectFailedJira(id: number, checked: boolean) {
  const next = new Set(selectedFailedJiraIds.value)
  if (checked) next.add(id)
  else next.delete(id)
  selectedFailedJiraIds.value = next
}

function toggleSelectAllFailedJira(checked: boolean) {
  const next = new Set<number>()
  if (checked) {
    for (const t of retryableFailedJiraTodos.value) next.add(t.id)
  }
  selectedFailedJiraIds.value = next
}

async function executeJiraRetry(ids: number[], fallbackError: string) {
  if (busy.value || !ids.length) return
  busy.value = true
  try {
    const raw = await api.retryJira(ids)
    const results = Array.isArray(raw) ? raw : []
    const queuedCount = results.filter(
      (r) => r.state === 'queued' || r.state === 'pending' || r.state === 'running'
    ).length
    const linkedCount = results.filter((r) => r.state === 'linked').length
    const failedItems = results.filter((r) => r.state === 'failed')
    const failedCount = failedItems.length
    const firstError = failedItems.find((r) => r.error)?.error || ''

    if (queuedCount > 0 || linkedCount > 0) {
      selectedFailedJiraIds.value = new Set()
    }
    if (failedCount > 0 && queuedCount === 0 && linkedCount === 0) {
      store.toast(
        firstError
          ? `重试失败（${failedCount} 条）：${firstError}`
          : `所选 ${failedCount} 条异常待办均未能加入 Jira 同步队列`,
        'error',
        4500
      )
    } else if (failedCount > 0) {
      const okParts: string[] = []
      if (queuedCount > 0) okParts.push(`成功入队 ${queuedCount} 条`)
      if (linkedCount > 0) okParts.push(`已同步 ${linkedCount} 条`)
      store.toast(
        `${okParts.join('、')}，失败 ${failedCount} 条${firstError ? `（${firstError}）` : ''}`,
        'info',
        4500
      )
    } else if (queuedCount > 0) {
      store.toast(`已将 ${queuedCount} 条异常待办重新加入 Jira 同步队列`, 'success')
    } else if (linkedCount > 0) {
      store.toast(`所选 ${linkedCount} 条待办已同步关联 Jira`, 'info')
    } else {
      store.toast('未有待办加入 Jira 同步队列，请刷新核对最新状态', 'info')
    }

    await refreshOverviewStats()
    if (queuedCount > 0 || linkedCount > 0) {
      store.emitLiveSync('todo')
    }
  } catch (err) {
    store.notifyError(err, fallbackError)
  } finally {
    busy.value = false
  }
}

async function retrySelectedFailedJira() {
  await executeJiraRetry(selectedRetryableJiraIds.value, '批量重试所选 Jira 失败')
}

async function retryAllFailedJira() {
  await executeJiraRetry(
    retryableFailedJiraTodos.value.map((t) => t.id),
    '批量重试 Jira 失败'
  )
}

// ==================== 4. 系统运行状态监控 ====================
const systemStatus = ref<SystemStatusResponse | null>(null)
const statusLoading = ref(false)
const statusError = ref('')
let statusAbort: AbortController | null = null
let statusSequence = 0

const statusItems = computed<SystemStatusItem[]>(() => systemStatus.value?.items || [])

const statusCounts = computed(() => {
  let ok = 0
  let warning = 0
  let error = 0
  let idle = 0
  for (const item of statusItems.value) {
    if (item.state === 'ok') ok++
    else if (item.state === 'warning') warning++
    else if (item.state === 'error') error++
    else idle++
  }
  return {
    total: statusItems.value.length,
    ok,
    warning,
    error,
    idle
  }
})

function statusStateMeta(state: SystemStatusItemState): {
  label: string
  tagCls: string
  cardCls: string
} {
  switch (state) {
    case 'ok':
      return { label: '正常', tagCls: 'tag-success', cardCls: 'is-ok' }
    case 'warning':
      return { label: '关注', tagCls: 'tag-warning', cardCls: 'is-warning' }
    case 'error':
      return { label: '异常', tagCls: 'tag-error', cardCls: 'is-error' }
    default:
      return { label: '空闲 / 未启用', tagCls: 'tag-default', cardCls: 'is-idle' }
  }
}

function formatByteSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return String(bytes)
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`
}

function formatStatusMetricValue(item: SystemStatusItem, metric: SystemStatusMetric): string {
  if (
    item.key === 'attachment_storage' &&
    metric.label === '占用字节' &&
    typeof metric.value === 'number'
  ) {
    return formatByteSize(metric.value)
  }
  return String(metric.value)
}

async function loadSystemStatus(manualRefresh = false) {
  statusAbort?.abort()
  const controller = new AbortController()
  statusAbort = controller
  const seq = ++statusSequence
  statusLoading.value = true
  statusError.value = ''
  try {
    const res = await api.getSystemStatus(controller.signal)
    if (controller.signal.aborted || seq !== statusSequence) return
    systemStatus.value = res
    if (manualRefresh) {
      store.toast('系统运行状态已刷新', 'success')
    }
  } catch (err) {
    if (controller.signal.aborted || seq !== statusSequence) return
    statusError.value =
      err instanceof Error && err.message ? err.message : '获取系统运行状态失败，请稍后重试'
    if (manualRefresh) {
      store.notifyError(err, '刷新系统运行状态失败')
    }
  } finally {
    if (statusAbort === controller) {
      statusAbort = null
    }
    if (seq === statusSequence) {
      statusLoading.value = false
    }
  }
}

async function refreshOverviewStats(silent = false) {
  const seq = ++overviewSequence
  if (!silent) overviewReady.value = false
  const tab = activeTab.value
  if (tab !== 'groups' && tab !== 'jira') return
  try {
    const [projList, todoList, log] = await Promise.all([
      api.listProjects('navigation'),
      tab === 'jira' ? api.listTodos({ include_verification: true }, 'fresh') : Promise.resolve(null),
      tab === 'jira' ? api.listAudit({ action: 'jira_verify', limit: 10 }).catch(() => null) : Promise.resolve([])
    ])
    if (seq !== overviewSequence || activeTab.value !== tab) return
    projects.value = Array.isArray(projList) ? projList : []
    if (todoList) allTodos.value = todoList
    verificationLog.value = log ?? []
    verificationLogError.value = log === null
    overviewReady.value = true
  } catch (error) {
    if (seq === overviewSequence) store.notifyError(error, '加载统计失败')
  }
}

let offLiveSync: (() => void) | null = null

watch(
  activeTab,
  (tab) => {
    if (tab === 'status') {
      void loadSystemStatus(false)
    } else {
      void refreshOverviewStats()
    }
  },
  { immediate: true }
)

onMounted(() => {
  void store.refreshCatalog()
  offLiveSync = store.onLiveSync((ev) => {
    if (ev.kind === 'catalog') {
      void store.refreshCatalog()
    } else if (ev.kind === 'project' || ev.kind === 'todo') {
      if (activeTab.value === 'groups' || activeTab.value === 'jira') {
        void refreshOverviewStats(true)
      } else if (activeTab.value === 'status') {
        void loadSystemStatus(false)
      }
    }
  })
})
onBeforeUnmount(() => {
  ++overviewSequence
  if (verificationTimer !== undefined) clearTimeout(verificationTimer)
  statusAbort?.abort()
  statusAbort = null
  if (offLiveSync) offLiveSync()
})
</script>

<template>
  <div>
    <div class="page-hd settings-page-hd">
      <h1 class="t-h1">后台设置</h1>
      <span class="t-xs t-3">
        {{
          store.isDedicatedAdmin.value
            ? '可管理人员、分组、模型、写作策略和助手规则。'
            : '可开通账号，管理普通成员、分组、模型、写作策略和助手规则。仅专用管理员可调整系统 SRE 角色。'
        }}
      </span>
    </div>

    <div class="tabs settings-tabs" role="tablist" aria-label="后台设置分类">
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: activeTab === 'people' }"
        :aria-selected="activeTab === 'people'"
        @click="switchTab('people')"
      >
        人员管理
        <span v-if="pendingCount > 0" class="tab-badge">{{ pendingCount }}</span>
      </button>
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: activeTab === 'groups' }"
        :aria-selected="activeTab === 'groups'"
        @click="switchTab('groups')"
      >
        项目分组
      </button>
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: activeTab === 'jira' }"
        :aria-selected="activeTab === 'jira'"
        @click="switchTab('jira')"
      >
        Jira 同步状态
      </button>
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: activeTab === 'status' }"
        :aria-selected="activeTab === 'status'"
        @click="switchTab('status')"
      >
        运行状态
        <span
          v-if="statusCounts.error > 0 || statusCounts.warning > 0"
          class="tab-badge"
          :class="{ 'tab-badge-error': statusCounts.error > 0 }"
        >
          {{ statusCounts.error + statusCounts.warning }}
        </span>
      </button>
      <button
        v-if="store.isManager.value"
        type="button"
        role="tab"
        class="tab"
        :class="{ active: activeTab === 'model' || activeTab === 'assistant' }"
        :aria-selected="activeTab === 'model' || activeTab === 'assistant'"
        @click="switchTab('model')"
      >
        AI 与模型管理
      </button>
    </div>

    <!-- ==================== Tab 1: 人员管理 ==================== -->
    <div v-if="activeTab === 'people'">
      <div class="filter-bar">
        <input
          v-model="peopleKw"
          type="text"
          class="input"
          placeholder="按姓名、域账号、部门或角色搜索"
        />
        <select v-model="roleFilter" class="select role-filter-select" aria-label="按角色筛选">
          <option value="">全部角色</option>
          <option value="pending">待开通{{ pendingCount > 0 ? ` (${pendingCount})` : '' }}</option>
          <option value="member">普通成员</option>
          <option value="sre">系统 SRE</option>
          <option value="admin">系统管理员</option>
        </select>
        <button
          v-if="pendingCount > 0"
          type="button"
          class="btn btn-sm pending-chip"
          :class="{ active: roleFilter === 'pending' }"
          @click="togglePendingFilter"
        >
          待开通 {{ pendingCount }} 人
        </button>
        <button type="button" class="btn" @click="openImportModal('single')">
          + 新增人员
        </button>
        <button type="button" class="btn btn-file-import" @click="openImportModal('excel')">
          批量导入人员
        </button>
        <span class="t-xs t-3" style="margin-left: auto">
          共 <b class="t-num">{{ store.state.people.length }}</b> 人 · 启用中
          <b class="t-num">{{ activeCount }}</b> 人
          <template v-if="pendingCount > 0">
            · <span class="pending-stat">待开通 <b class="t-num">{{ pendingCount }}</b> 人</span>
          </template>
        </span>
      </div>

      <div class="panel" style="padding: 0; overflow: hidden">
        <div v-if="filteredPeople.length > 0" class="table-wrap">
          <ResponsiveTable :stack-below="760" class="settings-table people-table">
            <thead>
              <tr>
                <th>姓名</th>
                <th class="col-account">域账号</th>
                <th class="col-dept">部门</th>
                <th class="col-email">邮箱</th>
                <th>手机号</th>
                <th class="col-role">系统角色</th>
                <th class="col-state">状态</th>
                <th class="col-op col-people-op">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="p in peoplePagination.items.value"
                :key="p.id"
                :class="{ 'row-pending': p.role === 'pending' }"
              >
                <td>
                  <span class="t-1">{{ p.name }}</span>
                  <span
                    v-if="isSelf(p)"
                    class="tag tag-processing"
                    style="margin-left: 6px"
                  >
                    当前登录
                  </span>
                  <span
                    v-if="isReservedAdmin(p)"
                    class="tag tag-default"
                    style="margin-left: 6px"
                    title="内置 admin 仅在管理主机维护"
                  >
                    内置兜底
                  </span>
                  <span
                    v-if="p.role === 'pending'"
                    class="tag tag-warning"
                    style="margin-left: 6px"
                  >
                    待开通
                  </span>
                </td>
                <td class="t-num t-2 account-cell">{{ p.id }}</td>
                <td class="t-2">{{ p.dept || '—' }}</td>
                <td class="t-num t-xs t-2">{{ p.email || '—' }}</td>
                <td class="t-num t-xs">{{ p.mobile || '—' }}</td>
                <td>
                  <span v-if="p.role === 'pending'" class="tag tag-warning">待开通</span>
                  <select
                    v-else-if="store.canAssignSreRole.value && !isReservedAdmin(p) && !isSelf(p)"
                    class="select role-select"
                    :value="effectiveRoleOf(p)"
                    :disabled="busy"
                    title="修改系统角色"
                    @change="handleRoleChange(p, $event)"
                  >
                    <option value="sre">系统 SRE</option>
                    <option value="member">普通成员</option>
                  </select>
                  <span
                    v-else
                    class="tag"
                    :class="roleTagClass(effectiveRoleOf(p))"
                    :title="roleReadonlyTitle(p)"
                  >
                    {{ roleLabel(effectiveRoleOf(p)) }}
                  </span>
                </td>
                <td>
                  <span v-if="!p.active" class="tag tag-default">已停用</span>
                  <span v-else-if="p.role === 'pending'" class="tag tag-warning">待开通</span>
                  <span v-else class="tag tag-success">启用</span>
                </td>
                <td class="col-op">
                  <template v-if="isReservedAdmin(p)">
                    <button
                      type="button"
                      class="btn btn-text btn-sm"
                      disabled
                      title="内置 admin 仅在管理主机维护"
                    >
                      编辑
                    </button>
                    <button
                      type="button"
                      class="btn btn-text btn-sm"
                      disabled
                      title="内置 admin 仅在管理主机维护"
                    >
                      {{ p.active ? '停用' : '启用' }}
                    </button>
                  </template>
                  <template v-else-if="!store.canEditPerson(p)">
                    <button
                      type="button"
                      class="btn btn-text btn-sm"
                      disabled
                      :title="editDisabledTitle(p)"
                    >
                      编辑
                    </button>
                    <button
                      type="button"
                      class="btn btn-text btn-sm"
                      disabled
                      :title="editDisabledTitle(p)"
                    >
                      {{ p.active ? '停用' : '启用' }}
                    </button>
                  </template>
                  <template v-else-if="p.role === 'pending'">
                    <button
                      type="button"
                      class="btn btn-primary btn-sm"
                      :disabled="busy"
                      @click="openEditPerson(p)"
                    >
                      开通
                    </button>
                  </template>
                  <template v-else>
                    <button
                      type="button"
                      class="btn btn-text btn-sm"
                      :disabled="busy"
                      @click="openEditPerson(p)"
                    >
                      编辑
                    </button>
                    <template v-if="p.active">
                      <span
                        v-if="isSelf(p)"
                        class="t-xs t-4"
                        style="margin-left: 6px"
                        title="请保留当前账号的角色和启用状态"
                      >
                        不可停用本人
                      </span>
                      <button
                        v-else
                        type="button"
                        class="btn btn-text btn-sm"
                        style="color: var(--error)"
                        :disabled="busy"
                        @click="requestDisablePerson(p)"
                      >
                        停用
                      </button>
                    </template>
                    <button
                      v-else
                      type="button"
                      class="btn btn-text btn-sm"
                      :disabled="busy"
                      @click="handleEnablePerson(p)"
                    >
                      启用
                    </button>
                  </template>
                </td>
              </tr>
            </tbody>
          </ResponsiveTable>
        </div>
        <CompactPagination
          v-if="filteredPeople.length > 0"
          v-model:page="peoplePagination.page.value"
          v-model:page-size="peoplePagination.pageSize.value"
          :total="peoplePagination.total.value"
          :page-sizes="[20, 50, 100]"
          unit="人"
          class="panel-pagination"
        />
        <div v-if="filteredPeople.length === 0" class="empty">
          <p>{{ store.state.people.length === 0 ? '先导入人员，否则没人能登录' : '未找到匹配的人员' }}</p>
        </div>
      </div>
    </div>

    <!-- ==================== Tab 2: 项目分组 ==================== -->
    <div v-else-if="activeTab === 'groups'">
      <div class="filter-bar">
        <button
          v-if="store.canManageGroups.value"
          type="button"
          class="btn btn-primary"
          :disabled="busy"
          @click="openCreateGroup"
        >
          + 新增分组
        </button>
        <div v-else class="readonly-notice">
          <span class="tag tag-default">只读</span>
          <span class="t-sm t-2">仅系统管理员或系统 SRE 可维护项目分组</span>
        </div>
        <span class="t-xs t-3" style="margin-left: auto">
          列表和议程默认按此排序。停用后仅新建项目不可选。
        </span>
      </div>

      <div class="panel" style="padding: 0; overflow: hidden">
        <div v-if="sortedGroups.length > 0" class="table-wrap">
          <ResponsiveTable :stack-below="580" class="settings-table groups-table">
            <thead>
              <tr>
                <th class="col-order">排序</th>
                <th>分组名称</th>
                <th class="col-proj-cnt">进行中项目数</th>
                <th class="col-state">状态</th>
                <th v-if="store.canManageGroups.value" class="col-op col-group-op">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="{ item: g, index: realIdx } in groupsPagination.indexedItems.value" :key="g.id">
                <td class="t-num">{{ realIdx + 1 }}</td>
                <td>
                  <span class="t-1">{{ g.name }}</span>
                  <span
                    v-if="g.kind === 'events'"
                    class="tag tag-processing"
                    style="margin-left: 6px"
                  >
                    系统预设
                  </span>
                </td>
                <td class="t-num">{{ overviewReady ? activeProjectCountByGroup.get(g.id) ?? 0 : '—' }}</td>
                <td>
                  <span v-if="g.active" class="tag tag-success">启用</span>
                  <span v-else class="tag tag-default">已停用</span>
                </td>
                <td v-if="store.canManageGroups.value" class="col-op">
                  <button
                    type="button"
                    class="mv-btn"
                    title="上移"
                    :disabled="busy || realIdx === 0"
                    @click="moveGroup(realIdx, -1)"
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    class="mv-btn"
                    title="下移"
                    :disabled="busy || realIdx === sortedGroups.length - 1"
                    @click="moveGroup(realIdx, 1)"
                  >
                    ↓
                  </button>
                  <button
                    type="button"
                    class="btn btn-text btn-sm"
                    style="margin-left: 8px"
                    :disabled="busy || g.kind === 'events'"
                    :title="g.kind === 'events' ? '系统预设分组不可重命名' : '重命名分组'"
                    @click="g.kind !== 'events' && openRenameGroup(g)"
                  >
                    重命名
                  </button>
                  <button
                    type="button"
                    class="btn btn-text btn-sm"
                    :style="{
                      color:
                        g.kind === 'events'
                          ? undefined
                          : g.active
                            ? 'var(--warning-text)'
                            : 'var(--primary)'
                    }"
                    :disabled="busy || g.kind === 'events'"
                    :title="g.kind === 'events' ? '系统预设分组不可停用' : g.active ? '停用分组' : '启用分组'"
                    @click="g.kind !== 'events' && toggleGroupActive(g)"
                  >
                    {{ g.active ? '停用' : '启用' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </ResponsiveTable>
        </div>
        <CompactPagination
          v-if="sortedGroups.length > 0"
          v-model:page="groupsPagination.page.value"
          v-model:page-size="groupsPagination.pageSize.value"
          :total="groupsPagination.total.value"
          :page-sizes="[15, 30, 50]"
          unit="个分组"
          class="panel-pagination"
        />
        <div v-if="sortedGroups.length === 0" class="empty">
          <p>
            {{
              store.canManageGroups.value
                ? '暂无项目分组，点击「+ 新增分组」创建'
                : '暂无项目分组'
            }}
          </p>
        </div>
      </div>
    </div>

    <!-- ==================== Tab 3: Jira 同步状态 ==================== -->
    <div v-else-if="activeTab === 'jira'">
      <div class="jira-kpi-row mb-4">
        <div class="jira-stat-card">
          <div class="num" :class="{ 't-warning': verificationTodos.length }">
            {{ overviewReady ? verificationTodos.length : '—' }}
          </div>
          <div class="lbl">同步待确认</div>
        </div>
        <div class="jira-stat-card">
          <div class="num">{{ overviewReady ? jiraStats.synced : '—' }}</div>
          <div class="lbl">已关联 Jira</div>
          <div v-if="overviewReady && jiraStats.readFailed" class="t-xs t-error">
            其中 {{ jiraStats.readFailed }} 条最近查单失败
          </div>
        </div>
        <div class="jira-stat-card">
          <div class="num">{{ overviewReady ? jiraStats.pending : '—' }}</div>
          <div class="lbl">排队/同步中</div>
        </div>
        <div class="jira-stat-card">
          <div class="num" :class="{ 't-error': jiraStats.failed > 0 }">
            {{ overviewReady ? jiraStats.failed : '—' }}
          </div>
          <div class="lbl">其他同步异常</div>
        </div>
        <div class="jira-stat-card">
          <div class="num t-2">{{ overviewReady ? jiraStats.unlinked : '—' }}</div>
          <div class="lbl">本地未转 Jira</div>
        </div>
      </div>

      <section v-if="overviewReady" class="panel mb-4" aria-label="待核实的建单请求">
        <div class="flex items-center justify-between gap-2">
          <h3 class="t-h3">待核实的建单请求</h3>
          <button type="button" class="btn btn-sm" :disabled="busy" @click="refreshOverviewStats(true)">刷新状态</button>
        </div>
        <p class="t-sm t-2 mt-2 mb-3">建单结果不明确时，自动重试已暂停。请先核对原请求，避免重复建单。</p>
        <div v-if="verificationTodos.length" class="table-wrap">
          <table class="table settings-table verification-table">
            <thead>
              <tr><th>待办 / 所属项目</th><th>跟进人</th><th>原建单请求编号</th><th>同步状态</th><th>操作</th></tr>
            </thead>
            <tbody>
              <tr v-for="t in verificationPages.items.value" :key="t.id">
                <td><b>{{ t.title }}</b><div class="t-xs t-3">{{ projectMap.get(t.project_id)?.name }}</div></td>
                <td>{{ store.personName(t.assignee) }}</td>
                <td class="t-num t-xs">{{ t.jira_request_id || '—' }}</td>
                <td><span class="tag tag-warning">同步待确认</span><div class="t-xs t-2 mt-1">{{ t.sync_error }}</div></td>
                <td>
                  <JiraVerificationAction :todo="t" :project="projectMap.get(t.project_id)" :busy="busy"
                    @resolved="onJiraVerified(t.project_id, $event.state === 'queued')" @refresh="refreshOverviewStats(true)" />
                </td>
              </tr>
            </tbody>
          </table>
          <CompactPagination
            v-model:page="verificationPages.page.value" v-model:page-size="verificationPages.pageSize.value"
            :total="verificationPages.total.value" :page-sizes="[10, 20, 50]" unit="条"
          />
        </div>
        <p v-else class="t-sm t-3" role="status">暂无待核实的建单请求</p>
      </section>

      <section v-if="overviewReady && (verificationLog.length || verificationLogError)" class="panel mb-4">
        <h3 class="t-h3 mb-3">最近核实记录</h3>
        <p v-if="verificationLogError" role="alert" class="t-sm t-error">记录加载失败，请刷新状态重试。</p>
        <div v-else class="table-wrap">
          <table class="table settings-table verification-table">
            <thead><tr><th>原建单标题</th><th>处理结果</th><th>操作人</th><th>核实时间</th></tr></thead>
            <tbody>
              <tr v-for="entry in verificationRows" :key="entry.id">
                <td>{{ entry.title }}</td>
                <td>{{ entry.result }}</td>
                <td>{{ store.personName(entry.actor) }}</td>
                <td class="t-num">{{ formatDateTime(entry.at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <div class="panel mb-4">
        <h3 class="t-h3 mb-3">Jira 同步规则</h3>
        <div class="jira-doc-item">
          <div class="doc-desc">
            <span class="tag tag-processing">同步中…</span>
            后台仅建单、查状态，不修改或删除 Jira 工单。可继续编辑本地待办。
          </div>
          <div class="doc-desc">
            <span class="tag tag-warning">同步待确认</span>
            由参与项目的系统 SRE 或专用管理员核实。已建单则关联，确认未建单且原请求已停止处理后才可重提。
          </div>
          <div class="doc-desc">
            <span class="tag tag-error">建单失败</span>
            本地修改已保留。仅参与该项目的系统管理员、系统 SRE 或对应 Jira 经办人可重试。
          </div>
        </div>
      </div>

      <div v-if="overviewReady && failedJiraTodos.length > 0" class="panel" style="padding: 0; overflow: hidden">
        <div
          class="flex items-center justify-between"
          style="padding: var(--sp-4) var(--sp-5); border-bottom: 1px solid var(--border-2); gap: 12px"
        >
          <div>
            <h3 class="t-h3">其他同步异常待办 ({{ failedJiraTodos.length }})</h3>
            <div class="t-xs t-3 mt-1">
              仅可重试本人参与项目的 Jira 异常任务{{
                retryableFailedJiraTodos.length < failedJiraTodos.length
                  ? '（查单失败、需人工核实的建单及无权限任务不可直接重试）'
                  : ''
              }}
            </div>
          </div>
          <div v-if="retryableFailedJiraTodos.length > 0" class="flex items-center gap-2" style="flex-wrap: wrap">
            <button
              v-if="selectedRetryableJiraIds.length > 0"
              type="button"
              class="btn btn-sm"
              :disabled="busy"
              @click="retrySelectedFailedJira"
            >
              重试所选 ({{ selectedRetryableJiraIds.length }})
            </button>
            <button
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="busy"
              @click="retryAllFailedJira"
            >
              {{
                retryableFailedJiraTodos.length === failedJiraTodos.length
                  ? '一键重试全部异常项'
                  : `一键重试可重试异常项 (${retryableFailedJiraTodos.length})`
              }}
            </button>
          </div>
        </div>
        <div class="table-wrap">
          <table class="table settings-table failed-jira-table">
            <thead>
              <tr>
                <th v-if="retryableFailedJiraTodos.length > 0" class="col-chk">
                  <input
                    type="checkbox"
                    :checked="isAllRetryableJiraSelected"
                    :indeterminate="isPartiallyRetryableJiraSelected"
                    title="全选全部可重试异常待办"
                    @change="toggleSelectAllFailedJira(($event.target as HTMLInputElement).checked)"
                  />
                </th>
                <th>待办标题</th>
                <th class="col-proj">所属项目</th>
                <th class="col-person">跟进人</th>
                <th>Jira 工单</th>
                <th class="col-sync-state">同步状态</th>
                <th>失败/提示原因</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="t in failedJiraPagination.items.value"
                :key="t.id"
                :class="{ selected: selectedFailedJiraIds.has(t.id) }"
              >
                <td v-if="retryableFailedJiraTodos.length > 0">
                  <input
                    type="checkbox"
                    :checked="selectedFailedJiraIds.has(t.id)"
                    :disabled="!canRetryFailedTodo(t)"
                    :title="canRetryFailedTodo(t) ? '勾选批量重试' : retryDisabledTitle(t)"
                    @change="toggleSelectFailedJira(t.id, ($event.target as HTMLInputElement).checked)"
                  />
                </td>
                <td>{{ t.title }}</td>
                <td class="t-2">{{ projectNameById(t.project_id) }}</td>
                <td>{{ store.personName(t.assignee) }}</td>
                <td>
                  <JiraStatus v-if="t.jira_key" :item="t" issue-only />
                  <span v-else class="t-3">—</span>
                </td>
                <td>
                  <span class="tag" :class="syncStateMeta(t).cls">
                    {{ syncStateMeta(t).label }}
                  </span>
                </td>
                <td class="t-error t-xs">{{ syncStateMeta(t).tip }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <CompactPagination
          v-model:page="failedJiraPagination.page.value"
          v-model:page-size="failedJiraPagination.pageSize.value"
          :total="failedJiraPagination.total.value"
          :page-sizes="[15, 30, 50]"
          unit="条"
          class="panel-pagination"
        />
      </div>
    </div>

    <!-- ==================== Tab 4: 运行状态 ==================== -->
    <div v-else-if="activeTab === 'status'">
      <div class="status-overview-bar panel mb-4">
        <div class="status-overview-left">
          <div class="flex items-center gap-2" style="flex-wrap: wrap">
            <span class="t-body t-1" style="font-weight: 600">系统运行健康概览</span>
            <template v-if="systemStatus">
              <span class="tag tag-success">正常 {{ statusCounts.ok }}</span>
              <span class="tag tag-warning">关注 {{ statusCounts.warning }}</span>
              <span class="tag tag-error">异常 {{ statusCounts.error }}</span>
              <span v-if="statusCounts.idle > 0" class="tag tag-default">
                空闲 / 未启用 {{ statusCounts.idle }}
              </span>
            </template>
          </div>
          <div class="t-xs t-3 mt-1">
            最近检查时间：
            <b class="t-num t-2">
              {{ systemStatus?.checked_at ? formatDateTime(systemStatus.checked_at) : '—' }}
            </b>
            <span> · 仅读取本地状态，不访问外部网关</span>
          </div>
        </div>

        <div class="status-overview-actions">
          <button
            type="button"
            class="btn"
            :disabled="statusLoading"
            @click="loadSystemStatus(true)"
          >
            {{ statusLoading ? '刷新中…' : '刷新状态' }}
          </button>
        </div>
      </div>

      <div v-if="statusError && !systemStatus" class="panel status-load-error mb-4" role="alert">
        <div class="t-body" style="font-weight: 600">未能加载运行状态</div>
        <div class="t-sm mt-1">{{ statusError }}</div>
        <div class="mt-2">
          <button
            type="button"
            class="btn btn-sm"
            :disabled="statusLoading"
            @click="loadSystemStatus(true)"
          >
            重试加载
          </button>
        </div>
      </div>

      <div v-else-if="statusLoading && !systemStatus" class="status-card-grid">
        <div v-for="n in 6" :key="n" class="panel status-skeleton-card">
          <div class="skeleton" style="width: 45%; height: 18px" />
          <div class="skeleton" style="width: 80%; height: 14px; margin-top: 10px" />
          <div class="skeleton" style="width: 100%; height: 48px; margin-top: 12px" />
        </div>
      </div>

      <div v-else-if="statusItems.length === 0" class="panel empty">
        <p>暂无运行状态检查项数据</p>
      </div>

      <div v-else class="status-card-grid">
        <article
          v-for="item in statusItems"
          :key="item.key"
          class="status-card"
          :class="[statusStateMeta(item.state).cardCls, { 'status-version': item.key === 'system_version' }]"
        >
          <header class="status-card-hd">
            <div class="status-card-title-row">
              <span class="status-dot" :class="statusStateMeta(item.state).cardCls" aria-hidden="true" />
              <h3 class="status-card-title">{{ item.label }}</h3>
            </div>
            <span class="tag" :class="statusStateMeta(item.state).tagCls">
              {{ statusStateMeta(item.state).label }}
            </span>
          </header>

          <div class="status-card-body">
            <p class="status-summary">{{ item.summary || '—' }}</p>

            <dl v-if="item.metrics && item.metrics.length > 0" class="status-metrics-grid">
              <div
                v-for="metric in item.metrics"
                :key="metric.label"
                class="status-metric-item"
                :class="{ 'model-name-metric': item.key === 'assistant' && ['全站默认', '最近调用'].includes(metric.label) }"
                :title="
                  item.key === 'attachment_storage' &&
                  metric.label === '占用字节' &&
                  typeof metric.value === 'number'
                    ? `${metric.value} 字节`
                    : undefined
                "
              >
                <dt class="status-metric-lbl">{{ metric.label }}</dt>
                <dd class="status-metric-val t-num">
                  {{ formatStatusMetricValue(item, metric) }}
                </dd>
              </div>
            </dl>

            <div class="status-times">
              <div class="status-time-row">
                <span class="t-3">{{ item.key === 'system_version' ? '最近迁移' : '最近运行' }}</span>
                <span class="t-num t-2">
                  {{ item.last_run_at ? formatDateTime(item.last_run_at) : '—' }}
                </span>
              </div>
              <div v-if="item.last_success_at" class="status-time-row">
                <span class="t-3">最近成功</span>
                <span class="t-num t-2">{{ formatDateTime(item.last_success_at) }}</span>
              </div>
              <div v-if="item.last_failure_at" class="status-time-row">
                <span class="t-3">最近失败</span>
                <span class="t-num t-error">{{ formatDateTime(item.last_failure_at) }}</span>
              </div>
            </div>

            <div
              v-if="item.last_error"
              class="status-error-box"
              :class="{ 'is-warn': item.state === 'warning' }"
              role="alert"
            >
              <strong>异常原因：</strong>
              <WritingNotice :text="item.last_error" />
            </div>
          </div>

          <footer
            v-if="item.key === 'jira_sync' || (item.key === 'wecom_push' && store.canAccessPush.value) || ['assistant', 'writing', 'writing_jobs'].includes(item.key)"
            class="status-card-ft"
          >
            <button
              v-if="item.key === 'jira_sync'"
              type="button"
              class="btn btn-sm"
              @click="switchTab('jira')"
            >
              前往 Jira 同步异常排查 →
            </button>
            <RouterLink
              v-else-if="item.key === 'wecom_push' && store.canAccessPush.value"
              to="/push"
              class="btn btn-sm"
            >
              前往消息推送排查 →
            </RouterLink>
            <template v-else-if="['assistant', 'writing', 'writing_jobs'].includes(item.key)">
              <button v-if="store.isManager.value" type="button" class="btn btn-sm" @click="switchTab('model')">
                前往 AI 与模型管理 →
              </button>
            </template>
          </footer>
        </article>
      </div>
    </div>

    <AssistantSettingsPanel
      v-else-if="(activeTab === 'model' || activeTab === 'assistant') && store.isManager.value"
      :key="JSON.stringify([store.state.user?.id, store.state.user?.role, activeTab])"
      :initial-sub-tab="activeTab === 'assistant' ? 'rules' : 'connections'"
    />

    <!-- ==================== 弹窗：编辑 / 开通单人信息 ==================== -->
    <AppModal
      :open="editPersonOpen"
      :title="isActivatingPending ? '开通人员权限' : '编辑人员信息'"
      width="480px"
      :dismissible="!busy"
      @close="!busy && (editPersonOpen = false)"
    >
      <template v-if="editPersonTarget">
        <div v-if="isActivatingPending" class="modal-callout mb-3">
          分配角色后将立即激活该域账号。
        </div>
        <div class="form-item">
          <label class="form-label">域账号</label>
          <input class="input t-num" :value="editPersonTarget.id" readonly disabled />
        </div>
        <div class="form-item">
          <label class="form-label">姓名<span class="req">*</span></label>
          <input
            v-model="editPersonName"
            type="text"
            maxlength="150"
            class="input"
            placeholder="请输入姓名"
          />
        </div>
        <div class="form-item">
          <label class="form-label">部门</label>
          <input
            v-model="editPersonDept"
            type="text"
            maxlength="30"
            class="input"
            placeholder="如 SRE组 / 运维组"
          />
        </div>
        <div class="form-item">
          <label class="form-label">邮箱</label>
          <input
            v-model="editPersonEmail"
            type="email"
            maxlength="64"
            class="input"
            placeholder="请输入工作邮箱"
          />
        </div>
        <div class="form-item">
          <label class="form-label" for="editPerson-mobile">手机号</label>
          <input id="editPerson-mobile" v-model="editPersonMobile" type="tel" class="input" maxlength="16" placeholder="企业微信绑定手机号" />
        </div>
        <div class="form-item" style="margin-bottom: 0">
          <label class="form-label">系统角色<span class="req">*</span></label>
          <input
            v-if="store.isSre.value"
            type="text"
            class="input"
            value="普通成员（系统 SRE 仅可分配普通成员）"
            readonly
            disabled
          />
          <select
            v-else
            v-model="editPersonRole"
            class="select"
            :disabled="isSelf(editPersonTarget)"
          >
            <option v-if="isActivatingPending" value="" disabled>
              请选择要授予的系统角色
            </option>
            <option value="member">普通成员</option>
            <option value="sre">系统 SRE</option>
          </select>
          <div v-if="isSelf(editPersonTarget)" class="form-tip">
            请保留当前登录账号的角色和启用状态
          </div>
          <div v-else-if="store.canAssignSreRole.value && isActivatingPending" class="form-tip">
            待开通账号必须明确选择系统 SRE 或普通成员，无默认角色
          </div>
        </div>
        <div v-if="editPersonNotice" class="modal-callout mt-2" role="status">
          {{ editPersonNotice }}
        </div>
        <div class="form-error edit-person-error" :class="{ show: Boolean(editPersonErr) }" style="margin-top: 8px" role="alert">
          <span>{{ editPersonErr }}</span>
          <button
            v-if="editPersonConflict"
            type="button"
            class="btn btn-sm"
            :disabled="busy"
            @click="refreshEditPersonConflict"
          >
            {{ busy ? '刷新中…' : '刷新最新资料' }}
          </button>
        </div>
      </template>
      <template #footer>
        <button type="button" class="btn" :disabled="busy" @click="editPersonOpen = false">取消</button>
        <button type="button" class="btn btn-primary" :disabled="busy || editPersonConflict" @click="saveEditPerson">
          {{ busy ? '提交中…' : isActivatingPending ? '确认开通' : '保存' }}
        </button>
      </template>
    </AppModal>

    <!-- ==================== 弹窗：新增 / 批量导入人员 ==================== -->
    <AppModal
      :open="importModalOpen"
      :title="importMode === 'single' ? '新增人员' : '批量导入人员'"
      :width="importMode === 'excel' ? '960px' : '680px'"
      :dismissible="!importBusy"
      @close="!importBusy && (importModalOpen = false)"
    >
      <div class="tabs-pill mb-4">
        <button
          type="button"
          class="tab pill-btn"
          :class="{ active: importMode === 'excel' }"
          :aria-pressed="importMode === 'excel'"
          :disabled="importBusy"
          @click="importMode = 'excel'"
        >
          Excel 导入
        </button>
        <button
          type="button"
          class="tab pill-btn"
          :class="{ active: importMode === 'single' }"
          :aria-pressed="importMode === 'single'"
          :disabled="importBusy"
          @click="importMode = 'single'"
        >
          单人表单添加
        </button>
        <button
          type="button"
          class="tab pill-btn"
          :class="{ active: importMode === 'batch' }"
          :aria-pressed="importMode === 'batch'"
          :disabled="importBusy"
          @click="importMode = 'batch'"
        >
          多行粘贴批量导入
        </button>
      </div>

      <PeopleExcelImport
        v-if="importMode === 'excel' && importModalOpen"
        ref="excelPanel"
        @imported="importModalOpen = false"
      />
      <div v-else-if="importMode === 'single'">
        <div class="form-item">
          <label class="form-label">域账号<span class="req">*</span></label>
          <input
            v-model="singleId"
            type="text"
            maxlength="128"
            class="input"
            placeholder="请输入域账号（最长 128 位）"
          />
          <div v-if="singleExistingPerson && isReservedAdmin(singleExistingPerson)" class="form-tip t-error">
            内置 admin 账号禁止在人员管理或导入中修改
          </div>
          <div
            v-else-if="singleExistingPerson"
            class="form-tip"
          >
            已存在账号：{{ singleExistingPerson.name }}（当前角色：{{ roleLabel(singleExistingPerson.role) }}）
          </div>
        </div>
        <div class="form-item">
          <label class="form-label">姓名<span class="req">*</span></label>
          <input
            v-model="singleName"
            type="text"
            maxlength="150"
            class="input"
            placeholder="请输入姓名"
          />
        </div>
        <div class="flex gap-3">
          <div class="form-item flex-1">
            <label class="form-label">部门</label>
            <input
              v-model="singleDept"
              type="text"
              maxlength="30"
              class="input"
              placeholder="如 SRE组"
            />
          </div>
          <div class="form-item flex-1">
            <label class="form-label">邮箱</label>
            <input
              v-model="singleEmail"
              type="email"
              maxlength="64"
              class="input"
              placeholder="请输入工作邮箱"
            />
          </div>
          <div class="form-item">
            <label class="form-label" for="single-mobile">手机号</label>
            <input id="single-mobile" v-model="singleMobile" type="tel" class="input" maxlength="16" placeholder="企业微信绑定手机号" />
          </div>
        </div>
        <div class="form-item" style="margin-bottom: 0">
          <label class="form-label">
            系统角色<span v-if="store.isSre.value || singleNeedsRole" class="req">*</span>
          </label>
          <input
            v-if="store.isSre.value"
            type="text"
            class="input"
            value="普通成员（系统 SRE 仅可分配普通成员）"
            readonly
            disabled
          />
          <select v-else v-model="singleRole" class="select">
            <option v-if="singleNeedsRole" value="" disabled>
              请选择系统角色（新增/待开通账号必选）
            </option>
            <option v-else value="">
              保持原角色（当前：{{ roleLabel(singleExistingPerson ? effectiveRoleOf(singleExistingPerson) : undefined) }}）
            </option>
            <option value="member">普通成员 (member)</option>
            <option value="sre">系统 SRE (sre)</option>
          </select>
          <div class="form-tip">
            {{
              store.isSre.value
                ? '系统 SRE 仅可维护待开通及普通成员账号，不可授予系统 SRE 或修改现有系统 SRE / 内置 admin。'
                : '可分配系统 SRE 或普通成员；内置 admin 仅在管理主机维护。'
            }}
          </div>
        </div>
        <div class="form-error" :class="{ show: Boolean(singleError) }" style="margin-top: 8px">
          {{ singleError }}
        </div>
      </div>

      <div v-else-if="importMode === 'batch'">
        <div class="form-item">
          <label class="form-label">
            <template v-if="store.isSre.value">
              每行一条：<code>域账号,姓名,角色,部门,邮箱,手机号</code>（系统 SRE 仅可分配 <code>member</code>，不可修改现有系统 SRE 或内置 <code>admin</code>）
            </template>
            <template v-else>
              每行一条：<code>域账号,姓名,角色,部门,邮箱,手机号</code>（新增/待开通必填 <code>member</code> 或 <code>sre</code>，已有账号留空保留原角色；内置 <code>admin</code> 禁止修改）
            </template>
          </label>
          <textarea
            v-model="batchText"
            class="textarea t-num"
            rows="6"
            placeholder="域账号,姓名,角色,部门,邮箱,手机号（英文逗号分隔，每行一人）"
          />
        </div>

        <div v-if="parsedBatchRows.length > 0" class="batch-preview">
          <div class="t-xs t-2 mb-2">
            解析预览：共 <b class="t-num">{{ parsedBatchRows.length }}</b> 行
          </div>
          <div class="table-wrap batch-preview-scroll">
            <table class="table batch-preview-table">
              <thead>
                <tr>
                  <th class="col-line">行号</th>
                  <th>域账号</th>
                  <th>姓名</th>
                  <th class="col-act">动作</th>
                  <th>目标角色</th>
                  <th>手机号</th>
                  <th>校验</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="r in batchPreviewPagination.items.value" :key="r.lineNo">
                  <td class="t-num t-3">#{{ r.lineNo }}</td>
                  <td class="t-num account-cell">{{ r.id || '—' }}</td>
                  <td>{{ r.name || '—' }}</td>
                  <td>
                    <span
                      class="tag"
                      :class="
                        r.actionLabel === '开通'
                          ? 'tag-warning'
                          : r.actionLabel === '新增'
                            ? 'tag-processing'
                            : 'tag-default'
                      "
                    >
                      {{ r.actionLabel }}
                    </span>
                  </td>
                  <td>
                    <template v-if="r.preserveRole && r.effectiveRole">
                      保持（{{ roleLabel(r.effectiveRole) }}）
                    </template>
                    <template v-else-if="r.effectiveRole">
                      {{ roleLabel(r.effectiveRole) }}
                    </template>
                    <span v-else class="t-error">未指定</span>
                  </td>
                  <td>{{ r.mobile || '—' }}</td>
                  <td>
                    <span v-if="r.error" class="t-error t-xs">{{ r.error }}</span>
                    <span v-else class="tag tag-success">通过</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <CompactPagination
            v-model:page="batchPreviewPagination.page.value"
            v-model:page-size="batchPreviewPagination.pageSize.value"
            :total="batchPreviewPagination.total.value"
            :page-sizes="[10, 25, 50]"
            unit="行"
            compact
            class="mt-2"
          />
        </div>

        <div class="form-error" :class="{ show: Boolean(batchError) }" style="margin-top: 8px">
          {{ batchError }}
        </div>
      </div>

      <template #footer>
        <button type="button" class="btn" :disabled="importBusy" @click="importModalOpen = false">取消</button>
        <button
          type="button"
          class="btn"
          :class="importMode === 'single' ? 'btn-primary' : 'btn-file-import'"
          :disabled="importBusy || (importMode === 'excel' && !excelPanel?.canCommit)"
          @click="submitImport"
        >
          {{ importBusy ? '提交中…' : importMode === 'single' ? '保存人员' : '确认导入人员' }}
        </button>
      </template>
    </AppModal>

    <!-- ==================== 弹窗：无未完成待办时直接确认停用 ==================== -->
    <AppModal
      :open="Boolean(confirmDisablePerson)"
      title="确认停用人员"
      width="460px"
      :dismissible="!busy"
      @close="!busy && (confirmDisablePerson = null)"
    >
      <p v-if="confirmDisablePerson" class="t-body t-1">
        确认停用 <b>{{ confirmDisablePerson.name }} ({{ confirmDisablePerson.id }})</b> 吗？
      </p>
      <p class="t-sm t-3 mt-2">
        该账号没有未完成的普通待办。如有未完成的整改待办，请先在对应事件中转交。停用后无法登录，历史记录保留，可重新启用。
      </p>
      <template #footer>
        <button type="button" class="btn" :disabled="busy" @click="confirmDisablePerson = null">取消</button>
        <button
          type="button"
          class="btn btn-danger"
          :disabled="busy"
          @click="executeDirectDisable"
        >
          {{ busy ? '处理中…' : '确认停用' }}
        </button>
      </template>
    </AppModal>

    <!-- ==================== 弹窗：停用拦截 · 转交未完成待办 ==================== -->
    <AppModal
      :open="transferModalOpen"
      title="停用拦截 · 请先转交未完成待办"
      width="760px"
      :dismissible="!busy"
      @close="!busy && (transferModalOpen = false)"
    >
      <template v-if="transferTargetPerson">
        <p class="t-sm t-2 mb-3">
          <b>{{ transferTargetPerson.name }} ({{ transferTargetPerson.id }})</b> 名下仍有
          <b class="t-error t-num">{{ transferTodos.length }}</b>
          条未完成待办。可逐条或统一指定新跟进人，转交后自动停用该账号。
        </p>

        <div v-if="!store.isManager.value" class="modal-callout modal-callout-error mb-3">
          当前账号无权代为转交未完成待办，请联系系统管理员或对应项目汇报人完成转交后再停用。
        </div>

        <div
          v-else-if="blockedTransferTodos.length > 0"
          class="modal-callout modal-callout-error mb-3"
        >
          <div>
            该成员在非您参与的项目中仍有未完成待办，请联系系统管理员或对应项目汇报人转交后再停用。
          </div>
          <div class="blocked-projects-list mt-2">
            <span class="t-xs">受阻项目（{{ blockedTransferProjects.length }}）：</span>
            <span
              v-for="bp in blockedTransferProjects"
              :key="bp.id"
              class="tag tag-error blocked-proj-tag"
            >
              {{ bp.name }}（{{ bp.count }} 条 · 汇报人：{{ bp.reporterName }}）
            </span>
          </div>
        </div>

        <template v-else>
          <div v-if="transferCandidates.length === 0" class="modal-callout modal-callout-error mb-3">
            暂无其他启用中的可选人员用于接手待办，请先启用或新增接手人员后再停用。
          </div>

          <div v-if="jiraLinkedTransferTodos.length > 0" class="modal-callout mb-3">
            其中 <b class="t-num">{{ jiraLinkedTransferTodos.length }}</b> 条待办已关联 Jira：仅转交本地跟进人，Jira 工单经办人保持原值。
          </div>

          <div v-if="transferCandidates.length > 0" class="batch-assign-bar mb-3">
            <span class="t-sm t-2">统一指定新跟进人：</span>
            <select
              class="select batch-assign-select"
              :value="transferBatchAssignee"
              @change="applyBatchTransferAssignee(($event.target as HTMLSelectElement).value)"
            >
              <option value="" disabled>请选择接手人员</option>
              <option v-for="c in transferCandidates" :key="c.id" :value="c.id">
                {{ c.name }} ({{ c.id }} · {{ roleLabel(effectiveRoleOf(c)) }})
              </option>
            </select>
          </div>
        </template>

        <div class="table-wrap transfer-table-scroll">
          <ResponsiveTable :stack-below="680" class="settings-table transfer-table">
            <thead>
              <tr>
                <th data-full>未完成待办</th>
                <th data-full class="col-proj">所属项目</th>
                <th class="col-prio">优先级</th>
                <th class="col-due">截止日期</th>
                <th class="col-assignee">转交给新跟进人</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="t in transferPagination.items.value"
                :key="t.id"
                :class="{ 'row-transfer-blocked': !canManageTransferTodo(t) }"
              >
                <td>
                  <div>{{ t.title }}</div>
                  <div v-if="Boolean(t.jira_key)" class="t-xs t-3 mt-1">
                    <JiraStatus :item="t" />
                    仅转交本地
                  </div>
                </td>
                <td class="t-2">
                  <span>{{ projectNameById(t.project_id) }}</span>
                  <span
                    v-if="!canManageTransferTodo(t)"
                    class="tag tag-error"
                    style="margin-left: 6px"
                  >
                    非参与项目
                  </span>
                </td>
                <td>
                  <span class="tag" :class="priorityTagClass(t.priority)">
                    {{ priorityLabel(t.priority) }}
                  </span>
                </td>
                <td class="t-num" :class="{ 't-error': t.overdue }">
                  {{ shortDate(t.end_date) }}
                </td>
                <td>
                  <span v-if="!store.isManager.value" class="t-xs t-error">无权代转</span>
                  <span v-else-if="!canManageTransferTodo(t)" class="t-xs t-error">
                    受阻（需管理员或项目汇报人转交）
                  </span>
                  <select
                    v-else
                    v-model="transferRowAssignees[t.id]"
                    class="select role-select"
                    :disabled="blockedTransferTodos.length > 0 || transferCandidates.length === 0"
                  >
                    <option value="" disabled>请选择新跟进人</option>
                    <option
                      v-for="c in transferCandidates"
                      :key="c.id"
                      :value="c.id"
                    >
                      {{ c.name }} ({{ c.id }})
                    </option>
                  </select>
                </td>
              </tr>
            </tbody>
          </ResponsiveTable>
        </div>
        <CompactPagination
          v-model:page="transferPagination.page.value"
          v-model:page-size="transferPagination.pageSize.value"
          :total="transferPagination.total.value"
          :page-sizes="[10, 20, 50]"
          unit="条"
          compact
          class="mt-2"
        />
      </template>

      <template #footer>
        <button type="button" class="btn" :disabled="busy" @click="transferModalOpen = false">取消</button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="busy || !canConfirmTransfer"
          @click="executeTransferAndDisable"
        >
          {{ busy ? '正在转交并停用…' : '确认转交并停用' }}
        </button>
      </template>
    </AppModal>

    <!-- ==================== 弹窗：新增 / 重命名分组 ==================== -->
    <AppModal
      :open="groupModalOpen"
      :title="editingGroup ? '重命名项目分组' : '新增项目分组'"
      width="440px"
      :dismissible="!busy"
      @close="!busy && (groupModalOpen = false)"
    >
      <div class="form-item" style="margin-bottom: 0">
        <label class="form-label">分组名称<span class="req">*</span></label>
        <input
          v-model="groupNameInput"
          type="text"
          maxlength="60"
          class="input"
          :disabled="busy"
          placeholder="请输入分组名称（≤60字）"
          @keydown.enter.prevent="saveGroupModal"
        />
        <div class="form-error" :class="{ show: Boolean(groupError) }">
          {{ groupError }}
        </div>
      </div>
      <template #footer>
        <button type="button" class="btn" :disabled="busy" @click="groupModalOpen = false">取消</button>
        <button type="button" class="btn btn-primary" :disabled="busy" @click="saveGroupModal">
          保存
        </button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.settings-page-hd {
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.settings-tabs {
  flex-wrap: wrap;
  row-gap: 0;
}

@media (max-width: 600px) {
  .settings-tabs { column-gap: var(--sp-3); }
}

.settings-table td {
  min-height: 44px;
  height: auto;
  font-size: var(--fs-sm);
}

.people-table .col-account {
  width: clamp(150px, 14%, 240px);
}

.people-table .col-dept {
  width: clamp(110px, 10%, 180px);
}

.people-table .col-email {
  width: clamp(160px, 16%, 260px);
}

.people-table .col-role {
  width: clamp(148px, 11em, 210px);
}

.people-table .col-state,
.groups-table .col-state {
  width: clamp(88px, 6.8em, 130px);
}

.people-table .col-people-op {
  width: clamp(156px, 11.5em, 220px);
}

.groups-table .col-order {
  width: clamp(68px, 5.2em, 100px);
}

.groups-table .col-proj-cnt {
  width: clamp(120px, 9.2em, 175px);
}

.groups-table .col-group-op {
  width: clamp(220px, 16.5em, 310px);
}

.failed-jira-table .col-chk {
  width: clamp(38px, 2.8em, 52px);
}

.failed-jira-table .col-proj {
  width: clamp(150px, 15%, 240px);
}

.failed-jira-table .col-person {
  width: clamp(96px, 7.5em, 148px);
}

.failed-jira-table .col-sync-state {
  width: clamp(128px, 9.8em, 185px);
}

.batch-preview-scroll {
  max-height: clamp(200px, 28dvh, 340px);
  overflow-y: auto;
}

.batch-preview-table .col-line {
  width: clamp(54px, 4.2em, 80px);
}

.batch-preview-table .col-act {
  width: clamp(64px, 5em, 96px);
}

.transfer-table-scroll {
  max-height: clamp(260px, 36dvh, 460px);
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: var(--radius);
}

.transfer-table .col-proj {
  width: clamp(140px, 16%, 220px);
}

.transfer-table .col-prio {
  width: clamp(72px, 5.6em, 108px);
}

.transfer-table .col-due {
  width: clamp(100px, 7.8em, 145px);
}

.transfer-table .col-assignee {
  width: clamp(185px, 14em, 260px);
}

.account-cell {
  overflow-wrap: anywhere;
  word-break: break-word;
}

.tab-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.45em;
  min-height: 1.45em;
  height: auto;
  padding: 0.1em 0.45em;
  margin-left: 6px;
  border-radius: 999px;
  font-size: calc(var(--fs-xs) * 0.92);
  line-height: 1.1;
  font-weight: 600;
  font-family: var(--font-num);
  background: var(--warning-bg);
  color: var(--warning-text);
  border: 1px solid var(--warning-border);
}

.role-filter-select {
  width: clamp(148px, 11vw, 210px);
  flex-shrink: 0;
}

.pending-chip {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
  flex-shrink: 0;
}

.pending-chip.active {
  background: var(--warning-text);
  border-color: var(--warning-text);
  color: #fff;
}

.pending-stat {
  color: var(--warning-text);
}

.row-pending td {
  background: color-mix(in srgb, var(--warning-bg) 45%, transparent);
}

.readonly-notice {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
}

.modal-callout {
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--warning-border);
  background: var(--warning-bg);
  color: var(--warning-text);
  font-size: var(--fs-sm);
}

.edit-person-error.show {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.modal-callout-error {
  border-color: var(--error-border);
  background: var(--error-bg);
  color: var(--error-text);
}

.blocked-projects-list {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.blocked-proj-tag {
  font-weight: 500;
}

.row-transfer-blocked td {
  background: color-mix(in srgb, var(--error-bg) 55%, transparent);
}

.role-select {
  min-height: var(--ctl-sm);
  height: auto;
  font-size: var(--fs-xs);
  padding: 0.2em var(--sp-2);
}

.mv-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: var(--ctl-sm);
  height: var(--ctl-sm);
  min-width: var(--ctl-sm);
  min-height: var(--ctl-sm);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  color: var(--text-2);
  cursor: pointer;
  margin-left: 4px;
  font-size: var(--fs-xs);
}

.mv-btn:hover:not([disabled]) {
  border-color: var(--primary);
  color: var(--primary);
}

.mv-btn[disabled] {
  opacity: 0.4;
  cursor: not-allowed;
}

.pill-btn {
  border: none;
  background: transparent;
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.25em var(--sp-3);
}

.batch-preview {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: var(--sp-3);
  background: var(--bg-page);
}

.panel-pagination {
  padding: var(--sp-2) var(--sp-4);
  border-top: 1px solid var(--border-2);
  background: var(--bg-card);
}

.batch-assign-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-3);
  background: var(--bg-page);
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
}

.batch-assign-select {
  width: clamp(220px, 18vw, 320px);
  max-width: 100%;
}

.verification-table td { overflow-wrap: anywhere; }
.verification-table td:last-child { white-space: nowrap; }

.jira-kpi-row {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: var(--sp-4);
}

.jira-stat-card {
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  padding: var(--sp-4) var(--sp-5);
  min-height: clamp(80px, 5rem + 0.8vw, 112px);
  display: flex;
  flex-direction: column;
  justify-content: center;
  border: 1px solid var(--border-2);
  box-shadow: var(--shadow-1);
}

.jira-stat-card .num {
  font-size: var(--fs-kpi);
  font-weight: 700;
  font-family: var(--font-num);
  color: var(--primary);
  line-height: 1.2;
}

.jira-stat-card .lbl {
  font-size: var(--fs-sm);
  color: var(--text-3);
  margin-top: 4px;
}

.jira-doc-item {
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-page);
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
}

.doc-desc + .doc-desc {
  margin-top: var(--sp-2);
}

.doc-desc {
  font-size: var(--fs-sm);
  color: var(--text-2);
  line-height: 1.75;
}

code {
  font-family: var(--font-num);
  font-size: var(--fs-xs);
  background: var(--bg-card);
  border: 1px solid var(--border);
  padding: 1px 5px;
  border-radius: var(--radius-sm);
}

.tab-badge-error {
  background: var(--error-bg);
  color: var(--error-text);
  border-color: var(--error-border);
}

.status-overview-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-3);
  padding: var(--sp-4) var(--sp-5);
}

.status-overview-left {
  min-width: 0;
}

.status-overview-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-left: auto;
}

.status-load-error {
  border: 1px solid var(--error-border);
  background: var(--error-bg);
  color: var(--error-text);
}

.status-card-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(max(min(100%, 340px), 30%), 1fr));
  gap: var(--sp-4);
}

.status-version {
  grid-column: 1 / -1;
}

@container (min-width: 1010px) {
  .status-version .status-card-body {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(max-content, 2.5fr) minmax(15em, 1fr);
    align-items: center;
  }

  .status-version .status-metrics-grid {
    grid-template-columns: minmax(max-content, 1.5fr) repeat(3, minmax(max-content, 1fr));
  }
}

.status-skeleton-card {
  min-height: 180px;
}

.status-card {
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-top: 3px solid var(--border);
  border-radius: var(--radius-lg);
  padding: var(--sp-4);
  box-shadow: var(--shadow-1);
  gap: var(--sp-3);
}

.status-card.is-ok {
  border-top-color: var(--success);
}

.status-card.is-warning {
  border-top-color: var(--warning);
}

.status-card.is-error {
  border-top-color: var(--error);
}

.status-card.is-idle {
  border-top-color: var(--text-4);
}

.status-card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.status-card-title-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: var(--radius-full);
  flex-shrink: 0;
  background: var(--text-4);
}

.status-dot.is-ok {
  background: var(--success);
}

.status-dot.is-warning {
  background: var(--warning);
}

.status-dot.is-error {
  background: var(--error);
}

.status-card-title {
  margin: 0;
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
  line-height: var(--lh-tight);
}

.status-card-body {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  flex: 1;
}

.status-summary {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--text-1);
  line-height: var(--lh-normal);
}

.status-metrics-grid {
  margin: 0;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-2);
}

@container (max-width: 260px) {
  .status-metrics-grid {
    grid-template-columns: 1fr;
  }
}

.status-metric-item {
  min-width: 0;
  padding: 6px 10px;
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--sp-2);
}

.status-metric-lbl {
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.status-metric-val {
  min-width: 0;
  overflow-wrap: anywhere;
  text-align: right;
  margin: 0;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}

.model-name-metric {
  grid-column: 1 / -1;
}
.model-name-metric .status-metric-lbl {
  flex-shrink: 0;
}

.status-times {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
  font-size: var(--fs-xs);
}

.status-time-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.status-error-box {
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  font-size: var(--fs-xs);
  line-height: 1.5;
  word-break: break-word;
}

.status-error-box.is-warn {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}

.status-card-ft {
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
  display: flex;
  justify-content: flex-end;
}

@media (max-width: 1100px) {
  .jira-kpi-row {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 680px) {
  .jira-kpi-row {
    grid-template-columns: 1fr;
  }
}
</style>
