<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterView, useRoute, useRouter } from 'vue-router'
import { sessionUnauthorizedEvent } from '@/api/client'
import AppModal from '@/components/AppModal.vue'
import { pendingCompletion, finishCompletion } from '@/stores/jiraCompletion'
import ToastHost from '@/components/ToastHost.vue'
import { useAppStore } from '@/stores/app'
import { postLoginPath, warmPageLists } from '@/router/navigation'

const store = useAppStore()
const route = useRoute()
const router = useRouter()
const retryingSession = ref(false)
const initialPageFailed = ref(false)

// A failed lazy import can leave the initial route unmatched even after the session recovers.
const removeRouteError = router.onError(() => {
  if (route.matched.length === 0) {
    initialPageFailed.value = true
  } else {
    store.toast('页面加载失败，请保留当前内容后刷新重试', 'error')
  }
})
onBeforeUnmount(removeRouteError)

function reloadPage() {
  window.location.reload()
}

watch(() => route.fullPath, () => finishCompletion(false))
onBeforeUnmount(() => finishCompletion(false))

function recheckBusinessSession() {
  if (store.state.user && !route.meta.public) void retrySession(false)
}

onMounted(() => window.addEventListener(sessionUnauthorizedEvent, recheckBusinessSession))
onBeforeUnmount(() => window.removeEventListener(sessionUnauthorizedEvent, recheckBusinessSession))

async function retrySession(warmLists = true) {
  if (retryingSession.value) return
  retryingSession.value = true
  try {
    await store.bootstrapSession(route.path, true)
    if (store.state.sessionError) return
    const user = store.state.user
    if (!user && !route.meta.public) {
      await nextTick()
      await router.replace({
        path: '/login',
        query: route.fullPath !== '/workbench' ? { redirect: route.fullPath } : undefined
      })
      return
    }
    if (user && route.name === 'login') {
      await router.replace(postLoginPath(route.query.redirect))
    } else if (user && user.role !== 'pending') {
      if (route.meta.requiresAudit && !store.canAccessAudit.value) {
        await router.replace('/workbench')
      } else if (route.meta.requiresPush && !store.canAccessPush.value) {
        await router.replace('/workbench')
      } else if (route.meta.requiresSettings && !store.canAccessSettings.value) {
        await router.replace('/workbench')
      } else if (warmLists) {
        warmPageLists(route.path, typeof route.query.mid === 'string' && /^[1-9]\d*$/.test(route.query.mid))
      }
    }
  } finally {
    retryingSession.value = false
  }
}
</script>

<template>
  <div v-if="initialPageFailed || store.state.sessionError" class="session-error-page" role="alert">
    <div class="session-error-card">
      <div class="session-error-badge">连接异常</div>
      <h1 class="t-h2">{{ initialPageFailed ? '页面加载失败' : '暂时无法连接服务' }}</h1>
      <p v-if="!initialPageFailed" class="t-sm t-2">{{ store.state.sessionError }}</p>
      <p class="t-xs t-3">当前页面地址已保留，请稍后重试。</p>
      <div class="session-error-actions">
        <button v-if="initialPageFailed" type="button" class="btn btn-primary" @click="reloadPage">
          重新加载
        </button>
        <button
          v-else
          type="button"
          class="btn btn-primary"
          :disabled="retryingSession"
          @click="retrySession()"
        >
          {{ retryingSession ? '正在重试…' : '重试' }}
        </button>
      </div>
    </div>
  </div>
  <RouterView v-else />
  <ToastHost />
  <AppModal :open="Boolean(pendingCompletion)" title="确认完成待办" width="480px" @close="finishCompletion(false)">
    <p v-if="pendingCompletion">完成「{{ pendingCompletion.title }}」后，将同步关闭 Jira 工单 <strong>{{ pendingCompletion.jiraKey }}</strong>。</p>
    <template #footer>
      <button class="btn" type="button" @click="finishCompletion(false)">取消</button>
      <button class="btn btn-primary" type="button" @click="finishCompletion(true)">确认完成</button>
    </template>
  </AppModal>
</template>

<style scoped>
.session-error-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sp-6);
  background: var(--bg-page);
}

.session-error-card {
  width: 440px;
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

.session-error-badge {
  align-self: flex-start;
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  background: var(--warning-bg);
  color: var(--warning-text);
  font-size: var(--fs-xs);
  font-weight: 500;
}

.session-error-actions {
  display: flex;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
}
</style>
