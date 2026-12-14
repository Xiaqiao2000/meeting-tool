<script setup lang="ts">
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { computed, reactive, ref } from 'vue'
import { ApiError } from '@/api/client'
import AppDrawer from '@/components/AppDrawer.vue'
import { push, weekLabels, type PushDraft, type PushRule, type PushRuleKind } from '@/api/push'
import { useAppStore } from '@/stores/app'

const SUMMARY_DEFAULT_MSG = '请核对近期项目进展，及时填写项目总结。'
const OVERDUE_DEFAULT_MSG = '以下待办任务已逾期，请及时跟进处理。'

const props = defineProps<{ rule: PushRule | null }>()
const emit = defineEmits<{ close: []; saved: []; conflict: [] }>()
const store = useAppStore()

const activeRule = ref<PushRule | null>(props.rule)
const initialKind: PushRuleKind = props.rule?.kind === 'overdue_todo' ? 'overdue_todo' : 'summary'

const draft = reactive<PushDraft>(
  props.rule
    ? {
        name: props.rule.name,
        kind: initialKind,
        group_id: props.rule.group_id,
        message: props.rule.message,
        lookback_days: props.rule.lookback_days ?? 7,
        include_remediation: props.rule.include_remediation ?? true,
        project_group_ids: Array.isArray(props.rule.project_group_ids)
          ? [...props.rule.project_group_ids]
          : [],
        weekdays: [...props.rule.weekdays],
        time: props.rule.time.slice(0, 5),
        enabled: props.rule.enabled
      }
    : {
        name: '',
        kind: 'summary',
        group_id: '',
        message: SUMMARY_DEFAULT_MSG,
        lookback_days: 7,
        include_remediation: true,
        project_group_ids: [],
        weekdays: [5],
        time: '16:00',
        enabled: true
      }
)

const busy = ref(false)
const refreshingConflict = ref(false)
const hasConflict = ref(false)
const ruleDeleted = ref(false)
const error = ref('')
const notice = ref('')

const isOverdue = computed(() => draft.kind === 'overdue_todo')

const groupOptions = computed(() => {
  const active = store.activeGroups.value
  const map = new Map(active.map((g) => [g.id, { id: g.id, name: g.name, inactive: false }]))
  for (const gid of draft.project_group_ids) {
    if (!map.has(gid)) {
      map.set(gid, { id: gid, name: store.groupName(gid), inactive: true })
    }
  }
  return Array.from(map.values())
})

function sameWeekdays(a: number[], b: number[]): boolean {
  if (a.length !== b.length) return false
  const sa = [...a].sort()
  const sb = [...b].sort()
  return sa.every((v, idx) => v === sb[idx])
}

function selectKind(nextKind: PushRuleKind) {
  if (draft.kind === nextKind) return
  draft.kind = nextKind
  error.value = ''

  if (nextKind === 'overdue_todo') {
    if (!draft.message.trim() || draft.message.trim() === SUMMARY_DEFAULT_MSG) {
      draft.message = OVERDUE_DEFAULT_MSG
    }
    if (!activeRule.value && sameWeekdays(draft.weekdays, [5]) && draft.time.slice(0, 5) === '16:00') {
      draft.weekdays = [1, 2, 3, 4, 5]
      draft.time = '09:30'
    }
  } else {
    if (!draft.message.trim() || draft.message.trim() === OVERDUE_DEFAULT_MSG) {
      draft.message = SUMMARY_DEFAULT_MSG
    }
    if (!activeRule.value && sameWeekdays(draft.weekdays, [1, 2, 3, 4, 5]) && draft.time.slice(0, 5) === '09:30') {
      draft.weekdays = [5]
      draft.time = '16:00'
    }
  }
}

function toggleProjectGroup(gid: number) {
  const idx = draft.project_group_ids.indexOf(gid)
  if (idx >= 0) {
    draft.project_group_ids.splice(idx, 1)
  } else {
    draft.project_group_ids.push(gid)
  }
}

function clearProjectGroups() {
  draft.project_group_ids = []
}

async function findLatestRule(id: number): Promise<PushRule | null> {
  let currentPage = 1
  while (true) {
    const data = await push.rules(currentPage)
    const found = data.items.find((item) => item.id === id)
    if (found) return found
    if (currentPage * 10 >= data.total || !data.items.length) return null
    currentPage += 1
  }
}

async function refreshLatestRule() {
  if (!activeRule.value || busy.value || refreshingConflict.value) return
  refreshingConflict.value = true
  error.value = ''
  notice.value = ''
  try {
    const latest = await findLatestRule(activeRule.value.id)
    emit('conflict')
    if (!latest) {
      ruleDeleted.value = true
      hasConflict.value = false
      error.value = '该推送任务已被其他人删除，无法继续保存。'
      return
    }
    activeRule.value = latest
    hasConflict.value = false
    notice.value = '已同步最新任务版本（当前编辑草稿已保留），核对后可再次点击保存任务。'
  } catch (e) {
    error.value = e instanceof Error ? e.message : '刷新最新任务失败'
  } finally {
    refreshingConflict.value = false
  }
}

async function save() {
  if (busy.value || refreshingConflict.value || ruleDeleted.value) return
  error.value = ''
  notice.value = ''
  if (draft.enabled && !draft.weekdays.length) {
    error.value = '请选择至少一个发送日'
    return
  }
  busy.value = true
  try {
    const fallbackDays = draft.kind === 'overdue_todo' ? [1, 2, 3, 4, 5] : [5]
    await push.save(activeRule.value, {
      ...draft,
      lookback_days: Math.max(1, Math.min(366, Number(draft.lookback_days) || 7)),
      include_remediation: Boolean(draft.include_remediation),
      project_group_ids: [...draft.project_group_ids].map((x) => Number(x)).filter((x) => x > 0),
      weekdays: draft.weekdays.length ? [...draft.weekdays].sort() : fallbackDays
    })
    hasConflict.value = false
    emit('saved')
  } catch (e) {
    if (e instanceof ApiError && e.status === 404 && activeRule.value) {
      ruleDeleted.value = true
      hasConflict.value = false
      error.value = '该推送任务已被其他人删除，无法继续保存。'
      emit('conflict')
    } else {
      error.value = e instanceof Error ? e.message : '保存失败'
      if (e instanceof ApiError && e.status === 409 && activeRule.value) {
        hasConflict.value = true
        emit('conflict')
      }
    }
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <AppDrawer
    :open="true"
    :title="rule ? '编辑推送任务' : '新建推送任务'"
    width="520px"
    @close="!busy && !refreshingConflict && emit('close')"
  >
    <form id="push-editor" class="push-fields" @submit.prevent="save">
      <div class="kind-section">
        <span class="field-caption">任务类型</span>
        <div class="kind-switcher" role="radiogroup" aria-label="推送任务类型">
          <button
            type="button"
            role="radio"
            class="kind-option"
            :class="{ active: draft.kind === 'summary' }"
            :aria-checked="draft.kind === 'summary'"
            @click="selectKind('summary')"
          >
            <span class="kind-title">项目总结提醒</span>
            <span class="kind-desc">按周期提醒未归档项目的 SRE 填写总结</span>
          </button>
          <button
            type="button"
            role="radio"
            class="kind-option"
            :class="{ active: draft.kind === 'overdue_todo' }"
            :aria-checked="draft.kind === 'overdue_todo'"
            @click="selectKind('overdue_todo')"
          >
            <span class="kind-title">待办逾期提醒</span>
            <span class="kind-desc">扫描逾期待办并在群内 @ 对应跟进人</span>
          </button>
        </div>
      </div>

      <label>
        任务名称
        <input
          v-model.trim="draft.name"
          class="input"
          required
          maxlength="80"
          :placeholder="isOverdue ? '如：每日逾期待办提醒' : '如：项目周报提醒'"
        />
      </label>

      <label>
        机器人 ID
        <input
          v-model.trim="draft.group_id"
          class="input"
          required
          maxlength="100"
          placeholder="填写推送接口的 robotId"
        />
      </label>

      <template v-if="!isOverdue">
        <label>
          提醒周期（含今天）
          <span class="days-input">
            <input
              v-model.number="draft.lookback_days"
              class="input"
              type="number"
              required
              min="1"
              max="366"
            />
            天
          </span>
        </label>
        <div class="form-tip">覆盖周期内未归档项目的 SRE。多人参与或跨项目时按账号去重。</div>
      </template>

      <template v-else>
        <div class="overdue-scope-box">
          <label class="switch-line">
            <input v-model="draft.include_remediation" type="checkbox" />
            <span>同时提醒事件整改逾期待办</span>
          </label>
          <div class="group-picker-hd">
            <span class="field-caption">项目分组范围</span>
            <button
              v-if="draft.project_group_ids.length"
              type="button"
              class="btn btn-text btn-sm"
              @click="clearProjectGroups"
            >
              清空（全部活跃项目）
            </button>
          </div>
          <div class="group-pills" role="group" aria-label="项目分组范围">
            <button
              type="button"
              class="group-pill"
              :class="{ active: draft.project_group_ids.length === 0 }"
              @click="clearProjectGroups"
            >
              全部活跃项目
            </button>
            <button
              v-for="g in groupOptions"
              :key="g.id"
              type="button"
              class="group-pill"
              :class="{ active: draft.project_group_ids.includes(g.id) }"
              :aria-pressed="draft.project_group_ids.includes(g.id)"
              @click="toggleProjectGroup(g.id)"
            >
              {{ g.name }}<span v-if="g.inactive" class="t-3">（已停用）</span>
            </button>
          </div>
          <div class="form-tip scope-tip">
            不选具体分组表示覆盖全部未归档活跃项目；支持同时提醒普通成员与 SRE，部分人缺手机号时仍可对其余人员正常发送。
          </div>
        </div>
      </template>

      <label>
        提醒正文
        <textarea
          v-model.trim="draft.message"
          class="textarea"
          required
          maxlength="500"
          rows="3"
        ></textarea>
      </label>
      <span class="form-tip">
        {{
          isOverdue
            ? '发送时自动附上逾期任务明细、逾期天数并 @ 对应跟进人。'
            : '发送时自动附上项目、总结填写状态和相关人员。'
        }}
      </span>

      <fieldset>
        <legend>发送计划</legend>
        <label class="switch-line">
          <input v-model="draft.enabled" type="checkbox" />
          启用定时推送
        </label>
        <template v-if="draft.enabled">
          <div class="week">
            <label v-for="(day, i) in weekLabels" :key="day">
              <input type="checkbox" :value="i + 1" v-model="draft.weekdays" />
              周{{ day }}
            </label>
          </div>
          <label>
            发送时间（北京时间）
            <ConfirmedDateTime class="input" type="time" v-model="draft.time" required />
          </label>
        </template>
      </fieldset>

      <div v-if="notice" role="status" class="push-conflict-notice">{{ notice }}</div>
      <div v-if="error" role="alert" class="form-error show push-editor-error">
        <span>{{ error }}</span>
        <button
          v-if="hasConflict"
          type="button"
          class="btn btn-sm"
          :disabled="busy || refreshingConflict"
          @click="refreshLatestRule"
        >
          {{ refreshingConflict ? '刷新中…' : '刷新最新版本' }}
        </button>
      </div>
    </form>

    <template #footer>
      <button type="button" class="btn" :disabled="busy || refreshingConflict" @click="emit('close')">
        取消
      </button>
      <button
        class="btn btn-primary"
        type="submit"
        form="push-editor"
        :disabled="busy || refreshingConflict || ruleDeleted"
      >
        {{ busy ? '保存中…' : '保存任务' }}
      </button>
    </template>
  </AppDrawer>
</template>

<style scoped>
.push-fields { display:grid; gap:16px }
.push-fields label:not(.switch-line) { display:grid; gap:6px }
.field-caption { font-size:var(--fs-sm); font-weight:600; color:var(--text-1) }
.kind-section { display:grid; gap:8px }
.kind-switcher { display:grid; grid-template-columns:1fr 1fr; gap:10px }
.kind-option {
  display:flex;
  flex-direction:column;
  align-items:flex-start;
  gap:4px;
  padding:10px 12px;
  border:1px solid var(--border);
  border-radius:var(--radius);
  background:var(--bg-card);
  color:var(--text-1);
  text-align:left;
  cursor:pointer;
  transition:border-color 0.15s ease, background-color 0.15s ease;
}
.kind-option:hover { border-color:var(--primary-border); background:var(--bg-hover) }
.kind-option.active {
  border-color:var(--primary);
  background:var(--primary-bg);
}
.kind-title { font-size:var(--fs-sm); font-weight:600; color:var(--text-1) }
.kind-option.active .kind-title { color:var(--primary) }
.kind-desc { font-size:var(--fs-xs); color:var(--text-2); line-height:1.4 }
.overdue-scope-box {
  display:grid;
  gap:10px;
  padding:12px;
  border:1px solid var(--border);
  border-radius:var(--radius);
  background:var(--bg-hover);
}
.group-picker-hd { display:flex; align-items:center; justify-content:space-between; gap:8px }
.group-pills { display:flex; flex-wrap:wrap; gap:6px }
.group-pill {
  padding:4px 10px;
  border:1px solid var(--border);
  border-radius:var(--radius-full);
  background:var(--bg-card);
  color:var(--text-2);
  font-size:var(--fs-xs);
  cursor:pointer;
  transition:border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}
.group-pill:hover { border-color:var(--primary-border); color:var(--primary) }
.group-pill.active {
  border-color:var(--primary);
  background:var(--primary-bg);
  color:var(--primary);
  font-weight:600;
}
.scope-tip { margin-top:0 !important }
.days-input { display:flex; align-items:center; gap:8px }
.days-input input { width:88px }
.form-tip { margin-top:-10px }
fieldset { border:1px solid var(--border); border-radius:var(--radius); padding:14px }
legend { padding:0 6px; font-weight:600 }
.switch-line, .week { display:flex; align-items:center; gap:8px }
.week { flex-wrap:wrap; margin:14px 0 }
.week label { display:flex !important; align-items:center }
.push-editor-error { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px }
.push-conflict-notice { background:var(--info-bg); border:1px solid var(--primary-border); color:var(--text-1); padding:8px 10px; border-radius:var(--radius); font-size:var(--fs-xs) }
</style>
