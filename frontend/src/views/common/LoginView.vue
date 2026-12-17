<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError } from '@/api/client'
import { PRODUCT_NAME } from '@/content/product'
import { formatServiceError, isServiceOrNetworkError, useAppStore } from '@/stores/app'
import { isValidDomainAccount } from '@/utils/format'
import { postLoginPath } from '@/router/navigation'

const REMEMBER_KEY = 'xmmx.remember.username.v2'

const store = useAppStore()
const route = useRoute()
const router = useRouter()

const isAdMode = computed(() => store.state.authMode === 'ad')
const isMixedMode = computed(() => store.state.authMode === 'mixed')

const username = ref('')
const password = ref('')
const remember = ref(false)

const usernameErrMsg = ref('')
const passwordErr = ref(false)
const serverError = ref('')
const canRetry = ref(false)
const loading = ref(false)

const displayError = computed(() => serverError.value || store.state.sessionError)
const showRetryButton = computed(() =>
  Boolean(
    (serverError.value && canRetry.value) ||
      (!serverError.value && store.state.sessionError)
  )
)

onMounted(() => {
  try {
    localStorage.removeItem('xmmx.remember.username')
    const saved = localStorage.getItem(REMEMBER_KEY)
    if (saved) {
      username.value = saved
      remember.value = true
    }
  } catch {
    // ignore storage access errors
  }
})

function onUsernameInput() {
  if (usernameErrMsg.value) usernameErrMsg.value = ''
  if (serverError.value) {
    serverError.value = ''
    canRetry.value = false
  }
}

function onPasswordInput() {
  if (password.value) passwordErr.value = false
  if (serverError.value) {
    serverError.value = ''
    canRetry.value = false
  }
}

async function handleRetry() {
  if (loading.value) return
  if (!serverError.value && store.state.sessionError) {
    loading.value = true
    try {
      await store.bootstrapSession(route.path, true)
      if (!store.state.sessionError && store.state.user) {
        await router.replace(postLoginPath(route.query.redirect))
      }
    } finally {
      loading.value = false
    }
    return
  }
  await handleLogin()
}

async function handleLogin() {
  if (loading.value) return

  const u = username.value.trim()
  const p = password.value

  serverError.value = ''
  canRetry.value = false

  if (!u) {
    usernameErrMsg.value = isAdMode.value
      ? '请输入企业域账号'
      : isMixedMode.value
        ? '请输入企业域账号或管理员账号'
        : '请输入账号'
  } else if ((isAdMode.value || isMixedMode.value) && !isValidDomainAccount(u)) {
    usernameErrMsg.value =
      '账号须以字母或数字开头，支持字母、数字、. _ - 及中间空格，最长 128 位'
  } else {
    usernameErrMsg.value = ''
  }

  passwordErr.value = !p

  if (usernameErrMsg.value || passwordErr.value) return

  const redirect = postLoginPath(route.query.redirect)
  const redirectPath = redirect.split('?')[0]

  loading.value = true
  try {
    const user = await store.login(
      u,
      p,
      redirectPath === '/projects' || redirectPath === '/archives' ? redirectPath : undefined
    )
    try {
      if (remember.value) {
        localStorage.setItem(REMEMBER_KEY, u)
      } else {
        localStorage.removeItem(REMEMBER_KEY)
      }
    } catch {
      // ignore storage access errors
    }

    if (user.role === 'pending') {
      store.toast('域账号已通过验证，等待开通权限', 'info')
    } else {
      store.toast('登录成功', 'success')
    }
    await router.replace(redirect)
  } catch (err) {
    if (isServiceOrNetworkError(err)) {
      canRetry.value = true
      serverError.value = formatServiceError(
        err,
        '服务暂不可用或网络连接异常，请稍后重试'
      )
    } else {
      canRetry.value = false
      if (err instanceof ApiError && err.message) {
        serverError.value = err.message
      } else if (err instanceof Error && err.message) {
        serverError.value = err.message
      } else {
        serverError.value = '账号或密码不正确'
      }
    }
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <aside class="login-brand" aria-label="品牌介绍">
      <div>
        <div class="brand-mark">{{ PRODUCT_NAME }}</div>
        <div class="brand-sub">项目管理与会议汇报平台</div>
      </div>
      <div v-if="!isAdMode" class="brand-foot">
        账号权限由系统管理员或系统 SRE 在人员管理中分配
      </div>
    </aside>

    <main class="login-pane">
      <form class="login-card" novalidate @submit.prevent="handleLogin">
        <div class="login-title-row">
          <h1>{{ isAdMode ? '企业域账号登录' : '登录系统' }}</h1>
          <span v-if="isAdMode" class="tag tag-processing">域控认证</span>
          <span v-else-if="isMixedMode" class="tag tag-processing">统一登录</span>
        </div>

        <div class="errbar" :class="{ show: Boolean(displayError) }" role="alert">
          <span class="errbar-text">{{ displayError }}</span>
          <button
            v-if="showRetryButton"
            type="button"
            class="btn btn-sm errbar-retry"
            :disabled="loading"
            @click="handleRetry"
          >
            {{ loading ? '重试中…' : '重试' }}
          </button>
        </div>

        <div class="form-item">
          <label class="form-label" for="login-username">
            {{ isAdMode ? '域账号' : '账号' }}<span class="req">*</span>
          </label>
          <input
            id="login-username"
            v-model="username"
            type="text"
            :maxlength="isAdMode || isMixedMode ? 128 : 150"
            class="input input-lg"
            :class="{ 'input-error': Boolean(usernameErrMsg) }"
            :placeholder="
              isAdMode
                ? '请输入企业域账号'
                : isMixedMode
                  ? '请输入企业域账号或管理员账号'
                  : '请输入账号'
            "
            autocomplete="username"
            :disabled="loading"
            @input="onUsernameInput"
          />
          <div class="form-error" :class="{ show: Boolean(usernameErrMsg) }">
            {{ usernameErrMsg }}
          </div>
        </div>

        <div class="form-item">
          <label class="form-label" for="login-password">
            密码<span class="req">*</span>
          </label>
          <input
            id="login-password"
            v-model="password"
            type="password"
            maxlength="128"
            class="input input-lg"
            :class="{ 'input-error': passwordErr }"
            :placeholder="isAdMode ? '请输入域账号密码' : '请输入密码'"
            autocomplete="current-password"
            :disabled="loading"
            @input="onPasswordInput"
          />
          <div class="form-error" :class="{ show: passwordErr }">请输入密码</div>
        </div>

        <div class="row-between">
          <label class="chk">
            <input v-model="remember" type="checkbox" :disabled="loading" />
            <span>记住账号</span>
          </label>
          <span class="t-xs t-3">仅本地保存用户名，不存密码</span>
        </div>

        <button
          type="submit"
          class="btn btn-primary btn-lg btn-block"
          :disabled="loading"
        >
          {{ loading ? '登录中…' : '登 录' }}
        </button>

        <div v-if="isAdMode" class="login-foot-note">
          首次登录未开通的域账号将进入待授权页，由系统管理员或系统 SRE 开通后使用。
        </div>
        <div v-else-if="isMixedMode" class="login-foot-note">
          员工请使用企业域账号登录；首次登录未开通的域账号将进入待授权页，由系统管理员或系统 SRE 开通后使用。
        </div>
      </form>
    </main>
  </div>
</template>

<style scoped>
.login-page {
  display: flex;
  min-height: 100vh;
  background: var(--bg-card);
}

.login-brand {
  width: clamp(360px, 42%, 720px);
  flex-shrink: 0;
  background: var(--primary-bg);
  color: var(--text-1);
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: clamp(32px, 4vw, 72px);
}

.brand-mark {
  font-size: calc(var(--fs-h1) * 1.25);
  font-weight: 700;
  letter-spacing: 1px;
  color: var(--primary);
  line-height: var(--lh-tight);
}

.brand-sub {
  margin-top: var(--sp-3);
  font-size: var(--fs-body);
  color: var(--text-2);
}

.brand-foot {
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.login-pane {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: clamp(24px, 3vw, 56px);
}

.login-card {
  width: clamp(400px, 28vw, 560px);
  max-width: 100%;
}

.login-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-6);
}

.login-card h1 {
  font-size: var(--fs-h1);
  margin: 0;
}

.errbar {
  display: none;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  font-size: var(--fs-sm);
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  margin-bottom: var(--sp-4);
}

.errbar.show {
  display: flex;
}

.errbar-text {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}

.errbar-retry {
  flex-shrink: 0;
}

.row-between {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-5);
}

.chk {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--text-2);
  cursor: pointer;
  user-select: none;
}

.login-foot-note {
  margin-top: var(--sp-6);
  text-align: center;
  font-size: var(--fs-xs);
  color: var(--text-3);
}

@media (max-width: 900px) {
  .login-brand {
    display: none;
  }
}
</style>
