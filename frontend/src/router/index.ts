import { createRouter, createWebHistory } from 'vue-router'
import { postLoginPath, warmPageLists } from './navigation'
import AppLayout from '@/components/AppLayout.vue'
import { bootstrapSession, useAppStore } from '@/stores/app'
import { appBasePath } from '@/utils/basePath'

const router = createRouter({
  history: createWebHistory(appBasePath()),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/common/LoginView.vue'),
      meta: { public: true, title: '登录' }
    },
    {
      path: '/',
      component: AppLayout,
      children: [
        {
          path: 'screen',
          name: 'ops-screen',
          component: () => import('@/views/screen/OpsScreenView.vue'),
          meta: { title: 'OPS 大屏' }
        },
        {
          path: '',
          redirect: '/workbench'
        },
        {
          path: 'workbench',
          name: 'workbench',
          component: () => import('@/views/common/WorkbenchView.vue'),
          meta: { title: '工作台' }
        },
        {
          path: 'projects',
          name: 'projects',
          component: () => import('@/views/projects/ProjectListView.vue'),
          meta: { title: '项目管理' }
        },
        {
          path: 'projects/:id',
          name: 'project-detail',
          component: () => import('@/views/projects/ProjectDetailView.vue'),
          meta: { title: '项目详情' }
        },
        {
          path: 'projects/:id/timeline',
          name: 'project-timeline',
          component: () => import('@/views/projects/ProjectTimelineView.vue'),
          meta: { title: '项目时间线' }
        },
        {
          path: 'archives',
          name: 'archives',
          component: () => import('@/views/projects/ArchiveListView.vue'),
          meta: { title: '归档管理' }
        },
        {
          path: 'todos',
          name: 'todos',
          component: () => import('@/views/todos/TodoListView.vue'),
          meta: { title: '待办列表' }
        },
        {
          path: 'meetings',
          name: 'meetings',
          component: () => import('@/views/meetings/MeetingListView.vue'),
          meta: { title: '会议中心' }
        },
        {
          path: 'meetings/new',
          name: 'meeting-create',
          component: () => import('@/views/meetings/MeetingCreateView.vue'),
          meta: { title: '创建会议' }
        },
        {
          path: 'meetings/:id',
          name: 'meeting-detail',
          component: () => import('@/views/meetings/MeetingDetailView.vue'),
          meta: { title: '会议详情' }
        },
        {
          path: 'meetings/:id/minutes',
          name: 'meeting-minutes',
          component: () => import('@/views/meetings/MeetingMinutesView.vue'),
          meta: { title: '会议纪要' }
        },
        {
          path: 'push',
          name: 'push-management',
          component: () => import('@/views/common/PushManagementView.vue'),
          meta: { title: '消息推送', requiresPush: true }
        },
        {
          path: 'audit',
          name: 'audit',
          component: () => import('@/views/common/AuditLogView.vue'),
          meta: { title: '审计日志', requiresAudit: true }
        },
        {
          path: 'settings',
          name: 'settings',
          component: () => import('@/views/common/AdminSettingsView.vue'),
          meta: { title: '后台设置', requiresSettings: true }
        }
      ]
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: '/workbench'
    }
  ]
})

router.beforeEach(async (to, from) => {
  await bootstrapSession(to.path)
  const store = useAppStore()
  const user = store.state.user

  // Preserve current page on 503 or network outage so user can retry without losing route
  if (store.state.sessionError) {
    return true
  }

  if (to.meta.public) {
    if (user && to.name === 'login') {
      return postLoginPath(to.query.redirect)
    }
    return true
  }

  if (!user) {
    return {
      path: '/login',
      query: to.fullPath !== '/workbench' ? { redirect: to.fullPath } : undefined
    }
  }

  // Pending AD account stays in-place on AppLayout's waiting screen (never mounts business views or warms lists)
  if (user.role === 'pending') {
    return true
  }

  if (to.meta.requiresAudit && !store.canAccessAudit.value) {
    store.toast('仅系统管理员或系统 SRE 可查看审计日志', 'error')
    return '/workbench'
  }

  if (to.meta.requiresPush && !store.canAccessPush.value) {
    store.toast('仅系统管理员或系统 SRE 可管理消息推送', 'error')
    return '/workbench'
  }

  if (to.meta.requiresSettings && !store.canAccessSettings.value) {
    store.toast('仅系统管理员或系统 SRE 可进入后台设置', 'error')
    return '/workbench'
  }

  if (to.path !== from.path || !from.name) {
    warmPageLists(to.path, typeof to.query.mid === 'string' && /^[1-9]\d*$/.test(to.query.mid))
  }
  return true
})

export default router
