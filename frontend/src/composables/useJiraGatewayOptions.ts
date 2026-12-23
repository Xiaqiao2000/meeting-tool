import { computed, ref } from 'vue'
import { api, ApiError } from '@/api/client'
import { useAppStore } from '@/stores/app'
import {
  EVENT_DEFAULT_CATEGORY,
  computeProjectJiraMembers,
  resolveEventJiraSystem,
  type EventJiraSystemResolution,
  type JiraCatalogState,
  type JiraSystemOption
} from '@/utils/jiraActions'

/**
 * 共享的 Jira 网关建单选项加载与项目成员状态管理，
 * 供 JiraSyncModal、IncidentAiTasksModal、IncidentReportWorkspace 共用，避免多处重复实现。
 */
export function useJiraGatewayOptions() {
  const store = useAppStore()
  const systems = ref<JiraSystemOption[]>([])
  const catalogState = ref<JiraCatalogState>('loading')
  const categories = ref<string[]>([])
  const defaultProjectKey = ref('YWFW')
  const createUrlConfigured = ref(false)
  const members = ref<Record<number, string[]>>({})
  const projectNames = ref<Record<number, string>>({})
  const loadingOptions = ref(false)
  const optionsLoaded = ref(false)
  const optionsError = ref('')

  function reset() {
    systems.value = []
    catalogState.value = 'loading'
    categories.value = []
    defaultProjectKey.value = 'YWFW'
    createUrlConfigured.value = false
    members.value = {}
    projectNames.value = {}
    loadingOptions.value = false
    optionsLoaded.value = false
    optionsError.value = ''
  }

  async function loadSystems(isCurrent: () => boolean = () => true): Promise<boolean> {
    catalogState.value = 'loading'
    systems.value = []
    try {
      const catalog = await api.listJiraSystems()
      if (!isCurrent()) return false
      systems.value = Array.isArray(catalog?.systems) ? catalog.systems : []
      catalogState.value = catalog?.configured
        ? systems.value.length
          ? 'ready'
          : 'empty'
        : 'unconfigured'
      return true
    } catch {
      if (isCurrent()) catalogState.value = 'error'
      return false
    }
  }

  async function loadOptions(isCurrent: () => boolean = () => true): Promise<boolean> {
    loadingOptions.value = true
    optionsError.value = ''
    try {
      if (!store.state.people.length) {
        await store.refreshCatalog()
        if (!isCurrent()) return false
      }
      const [projects, options] = await Promise.all([api.listProjects(), api.getJiraCreateOptions()])
      if (!isCurrent()) return false

      const defKey = (options.default_project_key || 'YWFW').trim().toUpperCase()
      createUrlConfigured.value = Boolean(options.create_url_configured)
      defaultProjectKey.value = defKey
      categories.value = Array.isArray(options.categories) ? options.categories : []

      const computedMembers = computeProjectJiraMembers(projects, store)
      projectNames.value = computedMembers.projectNames
      members.value = computedMembers.members
      optionsLoaded.value = true
      return true
    } catch (err) {
      if (isCurrent()) {
        optionsError.value =
          err instanceof ApiError && err.reference
            ? `建单选项加载失败（排查编号 ${err.reference}）`
            : '建单选项加载失败'
      }
      return false
    } finally {
      if (isCurrent()) loadingOptions.value = false
    }
  }

  async function refreshMembers(isCurrent: () => boolean = () => true): Promise<boolean> {
    await store.refreshCatalog()
    if (!isCurrent()) return false
    const projects = await api.listProjects('fresh')
    if (!isCurrent()) return false
    const computedMembers = computeProjectJiraMembers(projects, store)
    projectNames.value = computedMembers.projectNames
    members.value = computedMembers.members
    return true
  }

  function loadAll(isCurrent: () => boolean = () => true): Promise<[boolean, boolean]> {
    return Promise.all([loadSystems(isCurrent), loadOptions(isCurrent)])
  }

  function resolveEventSystem(eventSystem?: string | null): EventJiraSystemResolution {
    return resolveEventJiraSystem(eventSystem, systems.value, catalogState.value)
  }

  function eventCategory(current = ''): string {
    if (!optionsLoaded.value) return current
    if (current && categories.value.includes(current)) return current
    return categories.value.includes(EVENT_DEFAULT_CATEGORY) ? EVENT_DEFAULT_CATEGORY : ''
  }

  function membersForProject(projectId: number): string[] {
    return members.value[projectId] || []
  }

  function isCreateConfigured(detailConfigured?: boolean): boolean {
    if (detailConfigured === false) return false
    if (optionsLoaded.value) return createUrlConfigured.value
    return true
  }

  const catalogNoticeText = computed(() => {
    if (catalogState.value === 'error') return '系统清单加载失败，可手动输入系统 ID。'
    if (catalogState.value === 'empty') return '暂无投产系统，可手动输入系统 ID。'
    if (catalogState.value === 'unconfigured') return '尚未配置系统清单，可手动输入系统 ID。'
    return ''
  })

  return {
    systems,
    catalogState,
    categories,
    defaultProjectKey,
    createUrlConfigured,
    members,
    projectNames,
    loadingOptions,
    optionsLoaded,
    optionsError,
    catalogNoticeText,
    reset,
    loadSystems,
    loadOptions,
    refreshMembers,
    loadAll,
    resolveEventSystem,
    eventCategory,
    membersForProject,
    isCreateConfigured
  }
}
