<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { RouterLink } from 'vue-router'
import AiMark from '@/components/AiMark.vue'
import { useAppStore } from '@/stores/app'
import { useModelPreferences } from '@/utils/modelPreferences'

const store = useAppStore()
const { config, loading, error, load, setPreferred, modelLabel } = useModelPreferences()
const models = computed(() => [
  ...(config.value?.models ?? []),
  { id: 'local', label: '按记录整理 / 站内速查', description: '仅查找和整理站内记录，不调用模型。自由对话和 AI 改写需选用模型。' }
])
const globalLabel = computed(() => config.value?.default_id ? modelLabel(config.value.default_id) : '按记录整理')
onMounted(() => void load(true))
</script>

<template>
  <div class="preferences">
    <div class="page-hd">
      <h1 class="t-h1">我的默认模型</h1>
      <RouterLink v-if="store.isManager.value && config?.can_manage !== false" class="btn btn-primary"
        :to="{ path: '/settings', query: { tab: 'model' } }">
        AI 与模型管理
      </RouterLink>
    </div>
    <div v-if="error" class="feedback" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="btn btn-sm" :disabled="loading" @click="load(true)">重新加载</button>
    </div>
    <template v-if="config">
      <section class="panel preferred" aria-label="我的默认模型">
        <div>
          <h2 class="t-h3">我的默认模型</h2>
          <div class="preference-choice">
            <template v-if="config.fallback_from_unavailable">
              <strong>{{ modelLabel() }}</strong>
              <span class="tag tag-warning">已自动切换至全站默认</span>
            </template>
            <span v-else-if="config.preference_unavailable" class="t-error" role="status">
              {{ config.personal_id ? '原模型已停用' : '无法读取个人偏好' }}，请改选模型或跟随全站默认
            </span>
            <template v-else>
              <strong>{{ modelLabel() }}</strong>
              <span class="tag tag-default">{{ config.personal_id ? '个人设置' : '跟随全站默认' }}</span>
            </template>
          </div>
          <p v-if="config.fallback_from_unavailable" class="t-sm t-2">
            原模型已停用，可另选默认模型。
          </p>
          <p v-else class="t-sm t-2">仅对本人有效，问答和写作时可临时切换。</p>
        </div>
        <button v-if="config.personal_id || config.preference_unavailable" type="button" class="btn" :disabled="loading" @click="setPreferred('')">
          跟随全站默认
        </button>
      </section>
      <section class="panel options" aria-label="可用模型">
        <header>
          <h2 class="t-h3">可用模型</h2>
          <span class="t-sm t-2">全站默认 · {{ globalLabel }}</span>
          <button type="button" class="btn btn-text btn-sm" :disabled="loading" @click="load(true)">
            {{ loading ? '正在更新…' : '刷新' }}
          </button>
        </header>
        <p v-if="!config.models.length" class="no-models t-sm t-2">
          目前仅可用本地检索和模板。接入模型请联系系统 SRE 或专用管理员。
        </p>
        <ul>
          <li v-for="item in models" :key="item.id" :class="{ selected: item.id === config.personal_id }">
            <span class="option-icon"><AiMark :local="item.id === 'local'" /></span>
            <div class="option-body">
              <div class="option-name">
                <h3 class="t-body">{{ item.label }}</h3>
                <span v-if="item.id === config.default_id" class="tag tag-processing">全站默认</span>
                <span v-if="'reasoning' in item && item.reasoning" class="tag tag-default">推理模型</span>
              </div>
              <p v-if="item.description" class="t-sm t-2">{{ item.description }}</p>
            </div>
            <span v-if="item.id === config.personal_id" class="current t-sm">✓ 我的默认</span>
            <button v-else type="button" class="btn btn-sm" :disabled="loading" @click="setPreferred(item.id)">
              设为我的默认
            </button>
          </li>
        </ul>
      </section>
      <p class="t-xs t-2 hint">
        仅向模型发送本次所需的脱敏资料。个人总结和私密草稿不会自动外发。
      </p>
    </template>
    <div v-else-if="loading" class="panel t-sm" role="status">正在读取可用模型…</div>
  </div>
</template>

<style scoped>
.preferences {
  container-type: inline-size;
  overflow-wrap: anywhere;
}
.page-hd, .preferred, .preference-choice, header, .option-name, .feedback {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
}
.page-hd, .preferred, .feedback { justify-content: space-between; }
.feedback {
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--radius);
  margin-bottom: var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--error-text);
  background: var(--error-bg);
}
.preferred { gap: var(--sp-4); }
.preferred > div { flex: 1 1 440px; min-width: 0; }
.preference-choice { margin: var(--sp-2) 0; }
.preference-choice strong { font-size: var(--fs-h2); color: var(--primary-active); }
.options { margin-top: var(--sp-4); padding: 0; }
header { padding: var(--sp-3) var(--sp-5); }
header > span { flex: 1 1 auto; }
h1, h2, h3, p, ul { margin: 0; }
.no-models { padding: 0 var(--sp-5) var(--sp-4); }
ul { padding: 0; list-style: none; }
li {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: var(--sp-3);
  align-items: center;
  border-top: 1px solid var(--border-2);
  padding: var(--sp-4) var(--sp-5);
}
.option-name h3 { font-weight: 600; }
.option-body p { margin-top: var(--sp-1); line-height: 1.6; }
.option-icon {
  display: grid;
  place-items: center;
  width: var(--ctl-md);
  height: var(--ctl-md);
  color: var(--primary-active);
  background: var(--primary-bg);
  border-radius: var(--radius);
}
.current { color: var(--success-strong); font-weight: 600; }
.selected .option-icon { background: var(--success-bg); color: var(--success-strong); }
.hint { margin-top: var(--sp-4); line-height: 1.65; }
@container (max-width: 520px) {
  li { grid-template-columns: auto minmax(0, 1fr); gap: var(--sp-2); }
  li > :last-child { grid-column: 2; justify-self: start; }
  header, .preferred, li { padding: var(--sp-3); }
  .no-models { padding: 0 var(--sp-3) var(--sp-3); }
}
</style>
