<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { loadRouteLocation, RouterLink, RouterView, useRoute, useRouter } from 'vue-router'
import AccountAvatar from '@/components/AccountAvatar.vue'
import ActionDropdown, { type DropdownMenuItem } from '@/components/ActionDropdown.vue'
import AiMark from '@/components/AiMark.vue'
import ToolAssistantDrawer from '@/components/ToolAssistantDrawer.vue'
import { PRODUCT_NAME } from '@/content/product'
import { formatServiceError, isServiceOrNetworkError, useAppStore } from '@/stores/app'
import { parseSafeReturnPath, returnLabelForPath, warmPageLists } from '@/router/navigation'
import { roleLabel } from '@/utils/format'

const UserManualModal = defineAsyncComponent(() => import('@/components/UserManualModal.vue'))
const store = useAppStore()
const route = useRoute()
const router = useRouter()

interface MenuItem {
  title: string
  to: string
  matchPrefix: string
  access?: 'audit' | 'settings' | 'push'
}

const menuGroups: Array<{ group: string; items: MenuItem[] }> = [
  {
    group: '工作',
    items: [
      { title: '工作台', to: '/workbench', matchPrefix: '/workbench' },
      { title: '工作总结', to: '/work-summaries', matchPrefix: '/work-summaries' }
    ]
  },
  {
    group: '项目',
    items: [
      { title: '项目管理', to: '/projects', matchPrefix: '/projects' },
      { title: '项目冲刺', to: '/sprints', matchPrefix: '/sprints' },
      { title: '经验知识库', to: '/knowledge', matchPrefix: '/knowledge' },
      { title: '归档管理', to: '/archives', matchPrefix: '/archives' },
      { title: '待办列表', to: '/todos', matchPrefix: '/todos' }
    ]
  },
  {
    group: '会议',
    items: [
      { title: '会议中心', to: '/meetings', matchPrefix: '/meetings' },
      { title: 'OPS 大屏', to: '/screen', matchPrefix: '/screen' }
    ]
  },
  {
    group: '管理',
    items: [
      { title: '审计日志', to: '/audit', matchPrefix: '/audit', access: 'audit' },
      { title: '消息推送', to: '/push', matchPrefix: '/push', access: 'push' },
      { title: '后台设置', to: '/settings', matchPrefix: '/settings', access: 'settings' }
    ]
  }
]

const visibleGroups = computed(() => {
  return menuGroups
    .map((g) => ({
      group: g.group,
      items: g.items.filter((it) => {
        if (it.access === 'audit') return store.canAccessAudit.value
        if (it.access === 'push') return store.canAccessPush.value
        if (it.access === 'settings') return store.canAccessSettings.value
        return true
      })
    }))
    .filter((g) => g.items.length > 0)
})

const currentCrumb = computed(() => (route.meta.title as string) || '工作台')
const isScreen = computed(() => route.name === 'ops-screen')
const presenting = ref(false)
const sidebarCollapsed = ref(
  typeof window !== 'undefined' && window.localStorage?.getItem('ops_sidebar_collapsed') === '1'
)
function toggleSidebar() {
  sidebarCollapsed.value = !sidebarCollapsed.value
  try {
    window.localStorage?.setItem('ops_sidebar_collapsed', sidebarCollapsed.value ? '1' : '0')
  } catch {
    // ignore storage failures in private windows
  }
}

const userMenuItems = computed<DropdownMenuItem[]>(() => {
  const items: DropdownMenuItem[] = [
    { key: 'models', label: '我的模型', active: route.path === '/models', title: '设置我的默认 AI 模型' },
    { key: 'manual', label: '使用手册' }
  ]
  if (feedbackUrl.value) {
    items.push({ key: 'feedback', label: '问题反馈', href: feedbackUrl.value, target: '_blank', title: '在新标签页打开问题反馈' })
  } else {
    items.push({ key: 'feedback', label: '问题反馈', title: '问题反馈链接暂未配置' })
  }
  items.push({
    key: 'logout',
    label: loggingOut.value ? '退出中…' : '退出登录',
    danger: true,
    disabled: loggingOut.value,
    dividerBefore: true
  })
  return items
})

function onUserMenuSelect(key: string) {
  if (key === 'models') {
    void router.push('/models')
  } else if (key === 'manual') {
    openManual()
  } else if (key === 'feedback') {
    store.toast('问题反馈链接暂未配置', 'info')
  } else if (key === 'logout') {
    void handleLogout()
  }
}
const manualOpen = ref(false)
const manualTopic = ref('')
const manualTriggerRef = ref<HTMLButtonElement | null>(null)
const assistantOpen = ref(false)
const assistantTriggerRef = ref<HTMLButtonElement | null>(null)
const feedbackUrl = computed(() => {
  const value = store.state.feedbackUrl
  if (!/^https?:\/\//i.test(value)) return ''
  try {
    const url = new URL(value)
    return url.username || url.password ? '' : url.href
  } catch {
    return ''
  }
})

function openManual(topic = '') {
  manualTopic.value = topic
  manualOpen.value = true
}

function closeManual() {
  manualOpen.value = false
  void nextTick(() => {
    manualTriggerRef.value?.focus()
  })
}

function openAssistant() {
  if (presenting.value) return
  assistantOpen.value = true
}

function closeAssistant() {
  assistantOpen.value = false
  void nextTick(() => {
    assistantTriggerRef.value?.focus()
  })
}

function openManualFromAssistant(topic: string) {
  assistantOpen.value = false
  openManual(topic)
}
const entryMeeting = ref('')
const meetingInUrl = computed(() => {
  const id = route.query.mid
  return typeof id === 'string' && /^[1-9]\d*$/.test(id) ? id : ''
})
const safeBackPath = computed(() => parseSafeReturnPath(route.query.back))
const returnMeeting = computed(() => entryMeeting.value || meetingInUrl.value)
const screenReturnTo = computed(() => {
  if (safeBackPath.value) return safeBackPath.value
  return returnMeeting.value ? `/meetings/${returnMeeting.value}` : '/workbench'
})
const screenReturnLabel = computed(() => {
  if (safeBackPath.value) return returnLabelForPath(safeBackPath.value)
  return returnMeeting.value ? '返回会议详情' : '返回工作台'
})

const refreshingPending = ref(false)
const pendingError = ref('')
const loggingOut = ref(false)

const hasRouteAccess = computed(() => {
  if (!store.state.user || store.isPending.value) return false
  if (route.meta.requiresAudit && !store.canAccessAudit.value) return false
  if (route.meta.requiresPush && !store.canAccessPush.value) return false
  if (route.meta.requiresSettings && !store.canAccessSettings.value) return false
  return true
})

async function refreshPendingStatus() {
  if (refreshingPending.value) return
  refreshingPending.value = true
  pendingError.value = ''
  try {
    const user = await store.refreshSession(route.path)
    if (!user) {
      await nextTick()
      await router.replace({
        path: '/login',
        query: route.fullPath !== '/workbench' ? { redirect: route.fullPath } : undefined
      })
      return
    }
    if (user.role === 'pending') {
      store.toast('账号尚未开通，请联系系统 SRE 开通权限', 'info')
      return
    }
    store.toast(`权限已开通（${roleLabel(user.role)}）`, 'success')
    if (route.meta.requiresAudit && !store.canAccessAudit.value) {
      await router.replace('/workbench')
    } else if (route.meta.requiresPush && !store.canAccessPush.value) {
      await router.replace('/workbench')
    } else if (route.meta.requiresSettings && !store.canAccessSettings.value) {
      await router.replace('/workbench')
    } else {
      warmPageLists(
        route.path,
        typeof route.query.mid === 'string' && /^[1-9]\d*$/.test(route.query.mid)
      )
    }
  } catch (err) {
    if (isServiceOrNetworkError(err)) {
      pendingError.value = formatServiceError(err, '刷新状态失败，服务暂不可用或网络异常，请重试')
    } else {
      store.notifyError(err, '刷新状态失败')
    }
  } finally {
    refreshingPending.value = false
  }
}

function leavePresentation() {
  if (!presenting.value) return
  presenting.value = false
  if (document.fullscreenElement === document.documentElement) {
    document.exitFullscreen().catch(() => {})
  }
}

async function togglePresentation() {
  if (presenting.value) return leavePresentation()
  assistantOpen.value = false
  presenting.value = true
  try {
    await document.documentElement.requestFullscreen?.()
  } catch {
    // Embedded browsers can still present within their own window.
  }
}

function onFullscreenChange() {
  if (!document.fullscreenElement) presenting.value = false
}

function onEscape(event: KeyboardEvent) {
  if (event.key === 'Escape' && !event.defaultPrevented && !document.querySelector('dialog[open]')) {
    leavePresentation()
  }
}

watch(
  isScreen,
  (active) => {
    entryMeeting.value = active ? meetingInUrl.value : ''
    if (!active) leavePresentation()
  },
  { immediate: true }
)

watch(
  () => store.assistantRequest.seq,
  (seq) => {
    if (seq > 0 && !presenting.value) {
      assistantOpen.value = true
    }
  }
)

function warmLink(path: string) {
  if (store.isPending.value || route.path === path) return
  void loadRouteLocation(router.resolve(path)).catch(() => {})
  warmPageLists(path)
}
let idleWarm: number | undefined
onMounted(() => {
  if (!store.isPending.value && route.path === '/workbench' && window.requestIdleCallback) {
    idleWarm = window.requestIdleCallback(() => {
      if (!store.isPending.value && route.path === '/workbench') warmLink('/projects')
    })
  }
  document.addEventListener('fullscreenchange', onFullscreenChange)
  document.addEventListener('keydown', onEscape)
})
onBeforeUnmount(() => {
  if (idleWarm !== undefined) window.cancelIdleCallback(idleWarm)
  document.removeEventListener('fullscreenchange', onFullscreenChange)
  document.removeEventListener('keydown', onEscape)
  leavePresentation()
})

function isItemActive(item: MenuItem): boolean {
  return route.path === item.to || route.path.startsWith(`${item.matchPrefix}/`)
}

async function handleLogout() {
  if (loggingOut.value) return
  loggingOut.value = true
  try {
    await store.logout()
    store.toast('已退出登录', 'info')
    // Wait for protected views and their unsaved-draft guards to unmount before leaving.
    await nextTick()
    await router.replace('/login')
  } catch (err) {
    store.notifyError(err, '退出未完成，请重试')
  } finally {
    loggingOut.value = false
  }
}
</script>

<template>
  <!-- 域控已认证但尚未开通业务权限：仅展示等待授权、刷新状态与退出，保留原路由不拉业务数据 -->
  <div v-if="store.isPending.value" class="pending-page">
    <div class="pending-card">
      <div class="pending-head">
        <span class="tag tag-warning">等待授权</span>
        <span v-if="store.state.authMode === 'ad' || store.state.authMode === 'mixed'" class="t-xs t-3">域账号已通过验证</span>
      </div>
      <h1 class="t-h2">账号待开通访问权限</h1>
      <p class="t-sm t-2">
        当前账号 <b class="t-1">{{ store.state.user?.name }}</b>
        <span class="t-num t-3">（{{ store.state.user?.id }}）</span>
        尚未分配业务角色，请联系系统 SRE 在「后台设置 · 人员管理」开通权限。
      </p>
      <div v-if="pendingError" class="pending-alert" role="alert">
        {{ pendingError }}
      </div>
      <div class="pending-actions">
        <button
          type="button"
          class="btn btn-primary"
          :disabled="refreshingPending"
          @click="refreshPendingStatus"
        >
          {{ refreshingPending ? '正在刷新…' : pendingError ? '重试刷新' : '刷新状态' }}
        </button>
        <button type="button" class="btn" :disabled="refreshingPending || loggingOut" @click="handleLogout">
          {{ loggingOut ? '正在退出…' : '退出' }}
        </button>
      </div>
    </div>
  </div>

  <div
    v-else-if="store.state.user"
    class="layout"
    :class="{ 'screen-layout': isScreen, 'is-presenting': presenting, 'is-sidebar-collapsed': sidebarCollapsed }"
  >
    <aside v-if="!presenting && !sidebarCollapsed" class="sidebar">
      <div class="logo sidebar-logo-row">
        <span>{{ PRODUCT_NAME }}</span>
        <button
          type="button"
          class="sidebar-collapse-btn"
          title="收起左侧导航栏"
          aria-label="收起左侧导航栏"
          @click="toggleSidebar"
        >
          ‹
        </button>
      </div>
      <nav class="menu" aria-label="主导航">
        <template v-for="sec in visibleGroups" :key="sec.group">
          <div class="menu-group">{{ sec.group }}</div>
          <RouterLink
            v-for="item in sec.items"
            :key="item.to"
            :to="item.to"
            class="menu-item"
            @pointerenter="warmLink(item.to)"
            @focus="warmLink(item.to)"
            :class="{ active: isItemActive(item) }"
          >
            {{ item.title }}
          </RouterLink>
        </template>
      </nav>
    </aside>
    <div class="main">
      <header class="topbar">
        <div class="crumbs">
          <button
            v-if="!presenting"
            type="button"
            class="btn btn-sm btn-ghost sidebar-toggle-topbar"
            :aria-expanded="!sidebarCollapsed"
            :title="sidebarCollapsed ? '展开左侧导航栏' : '收起左侧导航栏'"
            @click="toggleSidebar"
          >
            <span aria-hidden="true">{{ sidebarCollapsed ? '☰' : '◧' }}</span>
          </button>
          <span>{{ PRODUCT_NAME }}</span>
          <span>/</span>
          <b>{{ currentCrumb }}</b>
        </div>
        <div class="topbar-right">
          <div v-if="isScreen" class="screen-actions">
            <RouterLink v-if="!presenting" class="btn" :to="screenReturnTo">
              {{ screenReturnLabel }}
            </RouterLink>
            <button type="button" class="btn btn-primary" :aria-pressed="presenting" @click="togglePresentation">
              {{ presenting ? '退出投屏' : '进入投屏' }}
            </button>
          </div>
          <button
            v-if="!presenting"
            ref="assistantTriggerRef"
            type="button"
            class="btn manual-trigger-btn assistant-trigger-btn"
            :class="isScreen ? '' : 'btn-sm'"
            aria-haspopup="dialog"
            :aria-expanded="assistantOpen"
            @click="openAssistant"
          >
            <AiMark class="manual-trigger-icon" />
            <span class="manual-trigger-label">工具助手</span>
          </button>
          <ActionDropdown
            v-if="store.state.user && !presenting"
            :items="userMenuItems"
            align="right"
            button-class="btn btn-sm user-menu-trigger"
            @select="onUserMenuSelect"
          >
            <template #trigger>
              <AccountAvatar :key="store.state.user.id" :user-id="store.state.user.id" />
              <span class="user-menu-name">{{ store.state.user.name || store.state.user.id }}</span>
              <span class="ad-caret" aria-hidden="true">▾</span>
            </template>
            <template #header>
              <div class="user-menu-hd">
                <div class="user-menu-hd-name">{{ store.state.user.name || store.state.user.id }}</div>
                <span class="tag tag-processing">{{ roleLabel(store.state.user.role) }}</span>
              </div>
              <div class="user-menu-divider" />
            </template>
          </ActionDropdown>
        </div>
      </header>
      <main class="content">
        <RouterView v-if="hasRouteAccess" />
      </main>
    </div>
    <UserManualModal
      v-if="manualOpen"
      :open="manualOpen"
      :initial-topic="manualTopic"
      :screen-scale="isScreen && presenting"
      @close="closeManual"
    />
    <ToolAssistantDrawer
      :open="assistantOpen && !presenting"
      @close="closeAssistant"
      @open-manual="openManualFromAssistant"
    />
  </div>
</template>

<style scoped>
.pending-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sp-6);
  background: var(--bg-page);
}

.pending-card {
  width: clamp(440px, 32vw, 600px);
  max-width: 100%;
  padding: var(--sp-6);
  border-radius: var(--radius-lg);
  border: 1px solid var(--border);
  background: var(--bg-card);
  box-shadow: var(--shadow-2);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.pending-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.pending-alert {
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--error-border);
  background: var(--error-bg);
  color: var(--error-text);
  font-size: var(--fs-sm);
}

.pending-actions {
  display: flex;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
}

.screen-layout {
  --screen-shell-height: var(--header-h);
  --screen-vw: calc((100vw - var(--sidebar-w)) / 100);
}
.screen-layout .topbar {
  position: sticky;
  top: 0;
  z-index: 10;
  flex-shrink: 0;
  min-height: var(--header-h);
  height: auto;
  flex-wrap: wrap;
  row-gap: 6px;
}
.screen-layout.is-presenting {
  --screen-shell-height: clamp(44px, 3vw, 74px);
  --screen-vw: 1vw;
}
.screen-layout.is-presenting .topbar {
  min-height: var(--screen-shell-height);
  padding: 4px clamp(16px, 1.4vw, 36px);
  font-size: clamp(0.875rem, 0.45rem + 0.55vw, 1.5rem);
}
.screen-layout.is-presenting .topbar .btn {
  font-size: clamp(0.875rem, 0.45rem + 0.5vw, 1.375rem);
  min-height: clamp(32px, 2.2em, 56px);
  padding: 0.3em 0.9em;
}
.screen-layout .content {
  padding: 0;
  max-width: none;
}
.crumbs {
  flex: none;
  white-space: nowrap;
}
@media (max-width: 900px) {
  .sidebar .logo {
    justify-content: center;
    padding-inline: var(--sp-2);
  }
  .crumbs > span { display: none; }
  .topbar { gap: var(--sp-2); }
}
.screen-layout .userbox {
  white-space: nowrap;
}
@media (max-width: 980px), (max-height: 600px) {
  .screen-layout:not(.is-presenting) .topbar {
    position: static;
  }
}
.topbar-right {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-left: auto;
  flex-wrap: wrap;
  justify-content: flex-end;
}
.screen-actions {
  display: flex;
  gap: var(--sp-2);
}
.manual-trigger-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.4em;
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary-active);
  font-weight: 500;
  white-space: nowrap;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}
.manual-trigger-btn:hover {
  background: var(--bg-card);
  border-color: var(--primary);
  color: var(--primary);
  box-shadow: var(--shadow-1);
}
.manual-trigger-btn:active,
.manual-trigger-btn[aria-expanded='true'] {
  background: var(--primary-bg);
  border-color: var(--primary);
  color: var(--primary-active);
}
.manual-trigger-btn:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.manual-trigger-icon {
  width: 1.15em;
  height: 1.15em;
  flex-shrink: 0;
  display: block;
}
.manual-trigger-label {
  line-height: 1.2;
}
.sidebar-logo-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.sidebar-collapse-btn {
  width: 24px;
  height: 24px;
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(255, 255, 255, 0.06);
  color: rgba(255, 255, 255, 0.78);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.sidebar-collapse-btn:hover {
  background: rgba(255, 255, 255, 0.16);
  color: #fff;
}
.sidebar-toggle-topbar {
  padding: 2px 7px;
  margin-right: 4px;
  font-size: 14px;
  color: var(--text-2);
}
.screen-layout.is-sidebar-collapsed {
  --screen-vw: 1vw;
}
.crumbs {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.user-menu-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px 3px 5px;
  border-radius: 999px;
}
.user-menu-name {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-1);
  max-width: 100px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.user-menu-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px 4px;
}
.user-menu-hd-name {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}
.user-menu-divider {
  height: 1px;
  margin: 4px 6px;
  background: var(--border-2);
}
</style>
