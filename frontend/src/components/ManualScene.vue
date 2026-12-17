<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { ManualFrame } from '@/content/manualDemos'

const props = defineProps<{
  frame: ManualFrame
  playing: boolean
}>()

// Static & complete when initially mounted with playing=false;
// runs once when playing becomes true, and pauses in-place if playing flips back to false mid-step.
const hasStarted = ref(props.playing)

watch(
  () => props.playing,
  (nowPlaying) => {
    if (nowPlaying) {
      hasStarted.value = true
    }
  }
)

type Tone = 'primary' | 'success' | 'warning' | 'danger' | 'neutral'
type FieldGlyph = 'date' | 'person' | 'text'

interface NormalizedRow {
  index: number
  label: string
  value: string
  tone: Tone
  isUserChat: boolean
  isNumeric: boolean
  gaugeWidth: string
  glyph: FieldGlyph
}

function detectTone(label: string, value: string, index: number): Tone {
  const cleanVal = value.trim()
  const combined = `${label} ${cleanVal}`
  const isZero = /^0(?:[%件条项个次天]|\/0)?$/.test(cleanVal)

  if (!isZero && /逾期|失败|异常|严重|超期|阻塞|故障|拒绝|错误|告警/.test(cleanVal)) {
    return 'danger'
  }
  if (/今天到期|今日到期|即将到期|临期|待确认|待补录|待处理|待同步|关注|风险|锁定|草稿|排队|未完/.test(cleanVal)) {
    return 'warning'
  }
  if (isZero || /已完成|完成|正常|已同步|已定稿|已发布|已恢复|已开通|通过|成功|就绪|有效/.test(cleanVal)) {
    return 'success'
  }
  if (/进行中|本周|本月|本季|当前|执行版|KM|模型|启用|已选/.test(combined)) {
    return 'primary'
  }
  if (!isZero && /逾期|阻塞|异常|风险/.test(label) && /^[1-9]\d*/.test(cleanVal)) {
    return 'danger'
  }
  if (/到期|临期|待办|关注/.test(label) && /^[1-9]\d*/.test(cleanVal)) {
    return 'warning'
  }
  return index === 0 ? 'primary' : 'neutral'
}

function detectGlyph(label: string, value: string): FieldGlyph {
  const combined = `${label} ${value}`
  if (/\d{4}[-./]\d{1,2}|\d{1,2}:\d{2}|日期|时间|周期|截止|季度|月|周|天/.test(combined)) {
    return 'date'
  }
  if (/人|账号|角色|成员|跟进|汇报|主持|经办|部门/.test(label)) {
    return 'person'
  }
  return 'text'
}

const normalizedRows = computed<NormalizedRow[]>(() => {
  const { kind, rows } = props.frame
  const amounts = kind === 'board' ? rows.map(([, value]) => Number(value)) : []
  const max = Math.max(1, ...amounts)
  return rows.map(([label, value], idx) => {
    const trimmedLabel = label.trim()
    const trimmedVal = value.trim()
    return {
      index: idx,
      label,
      value,
      tone: detectTone(trimmedLabel, trimmedVal, idx),
      isUserChat: /^(我|提问|本人|用户)$/.test(trimmedLabel) || (idx === 0 && trimmedVal.endsWith('？')),
      isNumeric: /^[+-]?\d+(?:\.\d+)?(?:%|项|条|个|天|人|次|分)?$/.test(trimmedVal),
      gaugeWidth: kind === 'board' ? (amounts[idx] / max) * 100 + '%' : '',
      glyph: detectGlyph(trimmedLabel, trimmedVal)
    }
  })
})
</script>

<template>
  <div
    class="ms-scene"
    :class="[
      `is-kind-${frame.kind}`,
      {
        'is-animated': hasStarted,
        'is-paused': hasStarted && !playing
      }
    ]"
    aria-hidden="true"
  >
    <!-- 顶部微缩应用栏：左侧场景图标 + title，右侧主色突出 action + 水波与手绘箭头鼠标锚点 -->
    <div class="ms-topbar">
      <div class="ms-title-group">
        <span class="ms-chrome-dots">
          <i class="ms-dot is-blue" />
          <i class="ms-dot is-soft" />
        </span>
        <span class="ms-kind-icon">
          <!-- board -->
          <svg v-if="frame.kind === 'board'" viewBox="0 0 16 16" fill="none">
            <rect x="1.8" y="2.2" width="5.2" height="5.2" rx="1.1" stroke="currentColor" stroke-width="1.4" />
            <rect x="9" y="2.2" width="5.2" height="3.4" rx="1" stroke="currentColor" stroke-width="1.4" />
            <rect x="1.8" y="9.4" width="5.2" height="4.4" rx="1" stroke="currentColor" stroke-width="1.4" />
            <rect x="9" y="7.4" width="5.2" height="6.4" rx="1.1" stroke="currentColor" stroke-width="1.4" />
          </svg>
          <!-- list -->
          <svg v-else-if="frame.kind === 'list'" viewBox="0 0 16 16" fill="none">
            <path d="M2.5 4.2h2M6.2 4.2h7.3M2.5 8h2M6.2 8h7.3M2.5 11.8h2M6.2 11.8h7.3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
          </svg>
          <!-- form -->
          <svg v-else-if="frame.kind === 'form'" viewBox="0 0 16 16" fill="none">
            <rect x="2" y="2.4" width="12" height="11.2" rx="1.8" stroke="currentColor" stroke-width="1.4" />
            <path d="M4.6 6h6.8M4.6 9.6h4.4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" />
          </svg>
          <!-- document -->
          <svg v-else-if="frame.kind === 'document'" viewBox="0 0 16 16" fill="none">
            <path d="M3.2 2.2h6.6l3 3v8.6a1 1 0 0 1-1 1H3.2a1 1 0 0 1-1-1V3.2a1 1 0 0 1 1-1Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" />
            <path d="M9.6 2.3v3.1h3.1M4.8 8.2h6.4M4.8 11h4.6" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" />
          </svg>
          <!-- chat -->
          <svg v-else-if="frame.kind === 'chat'" viewBox="0 0 16 16" fill="none">
            <path d="M2.4 3.4h11.2a1.2 1.2 0 0 1 1.2 1.2v5.6a1.2 1.2 0 0 1-1.2 1.2H6.8l-3.1 2.2v-2.2H2.4a1.2 1.2 0 0 1-1.2-1.2V4.6a1.2 1.2 0 0 1 1.2-1.2Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" />
          </svg>
          <!-- timeline -->
          <svg v-else viewBox="0 0 16 16" fill="none">
            <circle cx="3.6" cy="3.6" r="1.5" stroke="currentColor" stroke-width="1.4" />
            <circle cx="3.6" cy="12.4" r="1.5" stroke="currentColor" stroke-width="1.4" />
            <path d="M3.6 5.3v5.4M6.8 3.6h6.6M6.8 8h5.2M6.8 12.4h6.6" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" />
          </svg>
        </span>
        <span class="ms-title">{{ frame.title }}</span>
      </div>

      <div class="ms-action-zone">
        <div class="ms-action-pill">
          <span class="ms-action-text">{{ frame.action }}</span>
          <!-- 右侧专属落点靶位：保证手绘箭头鼠标落点在按钮右缘，绝不遮盖文字 -->
          <span class="ms-action-target">
            <span class="ms-target-dot" />
            <span class="ms-ripple ms-ripple-1" />
            <span class="ms-ripple ms-ripple-2" />
          </span>
        </div>

        <!-- 手绘感矢量箭头鼠标 -->
        <div class="ms-cursor">
          <svg class="ms-cursor-svg" viewBox="0 0 28 32" fill="none">
            <path
              class="ms-cursor-shadow"
              d="M4.9 3.9C5.3 10.6 5.7 18.1 6.2 24.3C6.3 25.4 7.5 25.8 8.3 25L12.3 20.7L16 27.7C16.5 28.6 17.7 28.9 18.6 28.4L20.1 27.6C21 27.1 21.3 25.9 20.8 25L17 18L23 17.3C24.1 17.2 24.5 15.9 23.7 15.1C18.4 10.7 11.5 6.4 6.3 3.2C5.5 2.7 4.8 3.1 4.9 3.9Z"
            />
            <path
              class="ms-cursor-body"
              d="M3.8 2.8C4.2 9.5 4.6 17 5.1 23.2C5.2 24.3 6.4 24.7 7.2 23.9L11.2 19.6L14.9 26.6C15.4 27.5 16.6 27.8 17.5 27.3L19 26.5C19.9 26 20.2 24.8 19.7 23.9L15.9 16.9L21.9 16.2C23 16.1 23.4 14.8 22.6 14C17.3 9.6 10.4 5.3 5.2 2.1C4.4 1.6 3.7 2 3.8 2.8Z"
            />
            <path
              class="ms-cursor-sketch"
              d="M5.7 5.1C9.8 7.8 15.1 11.1 19.6 14.7M6.1 7.2L6.8 20.5"
            />
          </svg>
        </div>
      </div>
    </div>

    <!-- 主舞台：6 种真正差异化的微缩 OPS 业务界面 -->
    <div class="ms-stage">
      <!-- 1. BOARD：看板指标卡片网格 -->
      <div v-if="frame.kind === 'board'" class="ms-board-grid">
        <div
          v-for="row in normalizedRows"
          :key="row.index"
          class="ms-board-card"
          :class="[`tone-${row.tone}`, `step-${row.index}`]"
        >
          <div class="ms-board-accent" />
          <div class="ms-board-head">
            <span class="ms-tone-dot" />
            <span class="ms-board-label">{{ row.label }}</span>
          </div>
          <div class="ms-board-val" :class="{ 'is-num': row.isNumeric }">
            {{ row.value }}
          </div>
          <div class="ms-board-meter">
            <span class="ms-board-meter-fill" :style="{ '--ms-gauge': row.gaugeWidth }" />
          </div>
        </div>
      </div>

      <!-- 2. LIST：待办/事项核对表格清单 -->
      <div v-else-if="frame.kind === 'list'" class="ms-list-table">
        <div
          v-for="row in normalizedRows"
          :key="row.index"
          class="ms-list-row"
          :class="[`tone-${row.tone}`, `step-${row.index}`]"
        >
          <div class="ms-list-main">
            <span class="ms-checkbox" :class="{ 'is-checked': row.index === 0 || row.tone === 'success' }">
              <svg viewBox="0 0 12 12" fill="none">
                <path
                  class="ms-check-stroke"
                  d="M2.3 6.2L4.9 8.7L9.7 3.5"
                  stroke="currentColor"
                  stroke-width="1.7"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                />
              </svg>
            </span>
            <span class="ms-list-label">{{ row.label }}</span>
          </div>
          <span class="ms-status-badge" :class="`tone-${row.tone}`">
            <i class="ms-badge-dot" />
            <span>{{ row.value }}</span>
          </span>
        </div>
      </div>

      <!-- 3. FORM：抽屉表单字段与输入态反馈 -->
      <div v-else-if="frame.kind === 'form'" class="ms-form-panel">
        <div
          v-for="row in normalizedRows"
          :key="row.index"
          class="ms-form-row"
          :class="[`tone-${row.tone}`, `step-${row.index}`]"
        >
          <div class="ms-form-label">
            <i class="ms-req-dot" :class="{ 'is-primary': row.index === 0 }" />
            <span>{{ row.label }}</span>
          </div>
          <div class="ms-form-input" :class="{ 'is-focus-field': row.index === 0 }">
            <span class="ms-form-val-wrap">
              <span class="ms-form-val">{{ row.value }}</span>
              <i v-if="row.index === 0" class="ms-caret" />
            </span>
            <span class="ms-field-icon">
              <svg v-if="row.glyph === 'date'" viewBox="0 0 14 14" fill="none">
                <rect x="1.8" y="2.6" width="10.4" height="9.4" rx="1.4" stroke="currentColor" stroke-width="1.25" />
                <path d="M1.8 5.4h10.4M4.5 1.5v2M9.5 1.5v2" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" />
              </svg>
              <svg v-else-if="row.glyph === 'person'" viewBox="0 0 14 14" fill="none">
                <circle cx="7" cy="4.6" r="2.2" stroke="currentColor" stroke-width="1.25" />
                <path d="M2.8 11.6c.7-2 2.3-3 4.2-3s3.5 1 4.2 3" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" />
              </svg>
              <svg v-else viewBox="0 0 14 14" fill="none">
                <path d="M2.6 7.3l2.7 2.7 6.1-6.1" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </span>
          </div>
        </div>
      </div>

      <!-- 4. DOCUMENT：总结报告 / 纪要纸张分栏稿 -->
      <div v-else-if="frame.kind === 'document'" class="ms-doc-sheet">
        <div class="ms-doc-spine" />
        <div class="ms-doc-sections">
          <div
            v-for="row in normalizedRows"
            :key="row.index"
            class="ms-doc-sec"
            :class="[`tone-${row.tone}`, `step-${row.index}`]"
          >
            <span class="ms-doc-sweep" />
            <div class="ms-doc-sec-key">
              <span class="ms-doc-mark" />
              <span class="ms-doc-heading">{{ row.label }}</span>
            </div>
            <div class="ms-doc-text">{{ row.value }}</div>
          </div>
        </div>
      </div>

      <!-- 5. CHAT：工具助手问答与引用气泡流 -->
      <div v-else-if="frame.kind === 'chat'" class="ms-chat-stream">
        <div
          v-for="row in normalizedRows"
          :key="row.index"
          class="ms-chat-item"
          :class="[row.isUserChat ? 'is-user' : 'is-assistant', `tone-${row.tone}`, `step-${row.index}`]"
        >
          <span class="ms-chat-avatar">
            <svg v-if="row.isUserChat" viewBox="0 0 14 14" fill="none">
              <circle cx="7" cy="4.8" r="2.3" stroke="currentColor" stroke-width="1.3" />
              <path d="M3 11.6c.7-1.9 2.2-2.8 4-2.8s3.3.9 4 2.8" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" />
            </svg>
            <svg v-else viewBox="0 0 14 14" fill="none">
              <path d="M7 1.8l1.2 3.1 3.1 1.2-3.1 1.2L7 10.4 5.8 7.3 2.7 6.1l3.1-1.2L7 1.8Z" fill="currentColor" />
            </svg>
          </span>
          <div class="ms-chat-bubble">
            <span class="ms-chat-role">{{ row.label }}</span>
            <span class="ms-chat-msg">{{ row.value }}</span>
          </div>
        </div>
      </div>

      <!-- 6. TIMELINE：项目 / 会议纵向脉络时间线 -->
      <div v-else class="ms-timeline-flow">
        <div class="ms-tl-rail">
          <span class="ms-tl-rail-fill" />
        </div>
        <div class="ms-tl-list">
          <div
            v-for="row in normalizedRows"
            :key="row.index"
            class="ms-tl-item"
            :class="[`tone-${row.tone}`, `step-${row.index}`]"
          >
            <span class="ms-tl-node">
              <i class="ms-tl-node-core" />
            </span>
            <div class="ms-tl-card">
              <span class="ms-tl-label">{{ row.label }}</span>
              <span class="ms-status-badge" :class="`tone-${row.tone}`">
                <i class="ms-badge-dot" />
                <span>{{ row.value }}</span>
              </span>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* ============================================================
   ManualScene.vue · 高保真蓝白 OPS 微缩操作演示
   完全基于 tokens.css 变量，无写死宽高、无截断、无计时器、鼠标不盖字
   ============================================================ */
.ms-scene {
  container-type: inline-size;
  container-name: manual-scene;
  box-sizing: border-box;
  width: 100%;
  min-height: 16.9em;
  display: flex;
  flex-direction: column;
  font-family: var(--font-sans);
  font-size: var(--fs-sm);
  line-height: var(--lh-tight);
  color: var(--text-1);
  background: linear-gradient(180deg, var(--bg-card) 0%, var(--bg-page) 100%);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  user-select: none;
  pointer-events: none;
  position: relative;
}

/* ===== 顶栏：左侧标题 + 右侧主色突出操作目标 ===== */
.ms-topbar {
  position: relative;
  z-index: 3;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
  padding: 0.64em 0.9em;
  background: var(--bg-card);
  border-bottom: 1px solid var(--border);
  border-radius: var(--radius-lg) var(--radius-lg) 0 0;
}

.ms-title-group {
  display: flex;
  align-items: center;
  gap: 0.45em;
  min-width: 0;
  flex: 1 1 auto;
}

.ms-chrome-dots {
  display: inline-flex;
  align-items: center;
  gap: 0.26em;
  flex-shrink: 0;
}

.ms-dot {
  display: block;
  width: 0.46em;
  height: 0.46em;
  border-radius: var(--radius-full);
}

.ms-dot.is-blue {
  background: var(--primary);
}

.ms-dot.is-soft {
  background: var(--primary-border);
}

.ms-kind-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.32em;
  height: 1.32em;
  border-radius: var(--radius-sm);
  background: var(--primary-bg);
  color: var(--primary);
  flex-shrink: 0;
}

.ms-kind-icon svg {
  width: 0.96em;
  height: 0.96em;
}

.ms-title {
  font-weight: 600;
  color: var(--text-1);
  overflow-wrap: anywhere;
  word-break: break-word;
}

/* ===== 右侧可点击目标 action 与鼠标/水波锚区 ===== */
.ms-action-zone {
  position: relative;
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  margin-left: auto;
}

.ms-action-pill {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 0.42em;
  padding: 0.28em 0.52em 0.28em 0.68em;
  border-radius: var(--radius);
  background: var(--primary);
  border: 1px solid var(--primary-active);
  color: var(--bg-card);
  font-size: 0.92em;
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.ms-action-text {
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ms-action-target {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 0.95em;
  height: 0.95em;
  border-radius: var(--radius-full);
  background: color-mix(in srgb, var(--bg-card) 24%, transparent);
  flex-shrink: 0;
}

.ms-target-dot {
  width: 0.34em;
  height: 0.34em;
  border-radius: var(--radius-full);
  background: var(--bg-card);
}

/* 水波纹扩散层（以右侧靶点为圆心，不干扰文字阅读） */
.ms-ripple {
  position: absolute;
  inset: -0.15em;
  border-radius: var(--radius-full);
  border: 1.5px solid var(--primary);
  opacity: 0;
  pointer-events: none;
}

/* 手绘箭头鼠标：锚定在 action 右下靶点外侧，尖端指向靶点，绝不遮盖文字 */
.ms-cursor {
  position: absolute;
  right: -0.45em;
  bottom: -1.18em;
  width: 1.42em;
  height: 1.62em;
  z-index: 5;
  pointer-events: none;
  transform-origin: 18% 12%;
  transform: translate(0.18em, 0.2em);
}

.ms-cursor-svg {
  width: 100%;
  height: 100%;
  display: block;
  overflow: visible;
}

.ms-cursor-shadow {
  fill: color-mix(in srgb, var(--primary-active) 20%, transparent);
}

.ms-cursor-body {
  fill: var(--bg-card);
  stroke: var(--primary-active);
  stroke-width: 1.75;
  stroke-linejoin: round;
  stroke-linecap: round;
}

.ms-cursor-sketch {
  stroke: var(--primary-border);
  stroke-width: 1.05;
  stroke-linecap: round;
  opacity: 0.85;
}

/* ===== 主体舞台 ===== */
.ms-stage {
  position: relative;
  z-index: 1;
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 0.96em 0.9em 0.92em;
}

/* 通用语义标签胶囊 */
.ms-status-badge {
  display: inline-flex;
  align-items: center;
  gap: 0.34em;
  padding: 0.18em 0.56em;
  border-radius: var(--radius-full);
  font-size: 0.88em;
  font-weight: 500;
  border: 1px solid var(--border);
  background: var(--bg-page);
  color: var(--text-2);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ms-badge-dot,
.ms-tone-dot {
  display: inline-block;
  width: 0.42em;
  height: 0.42em;
  border-radius: var(--radius-full);
  background: var(--text-3);
  flex-shrink: 0;
}

.ms-status-badge.tone-primary {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary-active);
}
.ms-status-badge.tone-primary .ms-badge-dot,
.tone-primary .ms-tone-dot {
  background: var(--primary);
}

.ms-status-badge.tone-success {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-strong);
}
.ms-status-badge.tone-success .ms-badge-dot,
.tone-success .ms-tone-dot {
  background: var(--success);
}

.ms-status-badge.tone-warning {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--text-1);
}
.ms-status-badge.tone-warning .ms-badge-dot,
.tone-warning .ms-tone-dot {
  background: var(--warning);
}

.ms-status-badge.tone-danger {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}
.ms-status-badge.tone-danger .ms-badge-dot,
.tone-danger .ms-tone-dot {
  background: var(--error);
}

/* ============================================================
   1. BOARD：看板三卡指标视图
   ============================================================ */
.ms-board-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.58em;
  align-items: stretch;
}

.ms-board-card {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 0.46em;
  padding: 0.68em 0.66em 0.62em;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.ms-board-card.step-0 {
  border-color: var(--primary-border);
  background: color-mix(in srgb, var(--primary-bg) 38%, var(--bg-card));
}

.ms-board-accent {
  height: 0.2em;
  width: 100%;
  border-radius: var(--radius-full);
  background: var(--primary-border);
}
.ms-board-card.tone-primary .ms-board-accent {
  background: var(--primary);
}
.ms-board-card.tone-success .ms-board-accent {
  background: var(--success);
}
.ms-board-card.tone-warning .ms-board-accent {
  background: var(--warning);
}
.ms-board-card.tone-danger .ms-board-accent {
  background: var(--error);
}

.ms-board-head {
  display: flex;
  align-items: center;
  gap: 0.34em;
}

.ms-board-label {
  font-size: 0.88em;
  color: var(--text-2);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ms-board-val {
  font-size: 1.14em;
  font-weight: 700;
  color: var(--text-1);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ms-board-val.is-num {
  font-family: var(--font-num);
  font-size: 1.42em;
  letter-spacing: -0.02em;
}

.ms-board-card.tone-danger .ms-board-val {
  color: var(--error-text);
}
.ms-board-card.tone-warning .ms-board-val {
  color: var(--text-1);
}
.ms-board-card.tone-success .ms-board-val {
  color: var(--success-strong);
}
.ms-board-card.tone-primary .ms-board-val {
  color: var(--primary-active);
}

.ms-board-meter {
  height: 0.26em;
  border-radius: var(--radius-full);
  background: var(--border-2);
  overflow: hidden;
}

.ms-board-meter-fill {
  display: block;
  height: 100%;
  width: var(--ms-gauge);
  border-radius: var(--radius-full);
  background: var(--primary);
  transform-origin: left center;
}
.ms-board-card.tone-success .ms-board-meter-fill {
  background: var(--success);
}
.ms-board-card.tone-warning .ms-board-meter-fill {
  background: var(--warning);
}
.ms-board-card.tone-danger .ms-board-meter-fill {
  background: var(--error);
}

/* ============================================================
   2. LIST：待办事项核对清单表格
   ============================================================ */
.ms-list-table {
  display: flex;
  flex-direction: column;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
}

.ms-list-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 0.35em 0.6em;
  padding: 0.56em 0.72em;
  border-bottom: 1px solid var(--border-2);
}

.ms-list-row:last-child {
  border-bottom: 0;
}

.ms-list-row.step-0 {
  background: color-mix(in srgb, var(--primary-bg) 52%, var(--bg-card));
}

.ms-list-main {
  display: flex;
  align-items: center;
  gap: 0.5em;
  min-width: 0;
  flex: 1 1 8em;
}

.ms-checkbox {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.08em;
  height: 1.08em;
  border-radius: var(--radius-sm);
  border: 1.4px solid var(--primary-border);
  background: var(--bg-card);
  color: transparent;
  flex-shrink: 0;
}

.ms-checkbox.is-checked {
  background: var(--primary);
  border-color: var(--primary);
  color: var(--bg-card);
}

.ms-checkbox svg {
  width: 0.8em;
  height: 0.8em;
}

.ms-check-stroke {
  stroke-dasharray: 14;
  stroke-dashoffset: 0;
}

.ms-list-label {
  font-weight: 500;
  color: var(--text-1);
  overflow-wrap: anywhere;
  word-break: break-word;
}

/* ============================================================
   3. FORM：抽屉表单字段与输入框视图
   ============================================================ */
.ms-form-panel {
  display: flex;
  flex-direction: column;
  gap: 0.46em;
  padding: 0.56em 0.68em;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
}

.ms-form-row {
  display: grid;
  grid-template-columns: minmax(4.8em, 34%) minmax(0, 1fr);
  align-items: center;
  gap: 0.35em 0.6em;
}

.ms-form-label {
  display: flex;
  align-items: center;
  gap: 0.34em;
  font-size: 0.9em;
  color: var(--text-2);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ms-req-dot {
  width: 0.36em;
  height: 0.36em;
  border-radius: var(--radius-full);
  background: var(--border);
  flex-shrink: 0;
}

.ms-req-dot.is-primary {
  background: var(--primary);
}

.ms-form-input {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.45em;
  padding: 0.32em 0.56em;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-page);
  color: var(--text-1);
  min-width: 0;
}

.ms-form-input.is-focus-field {
  background: var(--bg-card);
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--primary-bg);
}

.ms-form-val-wrap {
  display: inline-flex;
  align-items: center;
  gap: 0.2em;
  min-width: 0;
  flex: 1 1 auto;
}

.ms-form-val {
  font-size: 0.92em;
  font-weight: 500;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ms-caret {
  display: inline-block;
  width: 1.5px;
  height: 0.96em;
  background: var(--primary);
  flex-shrink: 0;
}

.ms-field-icon {
  display: inline-flex;
  align-items: center;
  color: var(--primary);
  flex-shrink: 0;
}

.ms-field-icon svg {
  width: 0.92em;
  height: 0.92em;
}

/* ============================================================
   4. DOCUMENT：总结报告 / 会议纪要纸张分栏视图
   ============================================================ */
.ms-doc-sheet {
  position: relative;
  display: flex;
  align-items: stretch;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
  overflow: hidden;
}

.ms-doc-spine {
  width: 0.26em;
  flex-shrink: 0;
  background: linear-gradient(180deg, var(--primary) 0%, var(--primary-border) 100%);
}

.ms-doc-sections {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.ms-doc-sec {
  position: relative;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 0.28em 0.65em;
  padding: 0.54em 0.75em;
  border-bottom: 1px dashed var(--border);
}

.ms-doc-sec:last-child {
  border-bottom: 0;
}

.ms-doc-sec.step-0 {
  background: color-mix(in srgb, var(--primary-bg) 42%, var(--bg-card));
}

.ms-doc-sweep {
  position: absolute;
  inset: 0;
  background: linear-gradient(
    90deg,
    transparent 0%,
    color-mix(in srgb, var(--primary-bg) 75%, transparent) 50%,
    transparent 100%
  );
  opacity: 0;
  pointer-events: none;
}

.ms-doc-sec-key {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 0.4em;
  flex-shrink: 0;
}

.ms-doc-mark {
  display: inline-block;
  width: 0.48em;
  height: 0.48em;
  border-radius: 1.5px;
  background: var(--primary);
  box-shadow: 0 0 0 2px var(--primary-bg);
  flex-shrink: 0;
}

.ms-doc-heading {
  font-weight: 600;
  color: var(--text-1);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ms-doc-text {
  position: relative;
  font-size: 0.92em;
  color: var(--text-2);
  background: var(--bg-page);
  padding: 0.14em 0.5em;
  border-radius: var(--radius-sm);
  border-left: 2px solid var(--primary-border);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ms-doc-sec.tone-warning .ms-doc-text {
  background: var(--warning-bg);
  border-left-color: var(--warning);
  color: var(--text-1);
}

.ms-doc-sec.tone-danger .ms-doc-text {
  background: var(--error-bg);
  border-left-color: var(--error);
  color: var(--error-text);
}

.ms-doc-sec.tone-success .ms-doc-text {
  background: var(--success-bg);
  border-left-color: var(--success);
  color: var(--success-strong);
}

/* ============================================================
   5. CHAT：工具助手对话气泡流
   ============================================================ */
.ms-chat-stream {
  display: flex;
  flex-direction: column;
  gap: 0.44em;
}

.ms-chat-item {
  display: flex;
  align-items: flex-start;
  gap: 0.46em;
}

.ms-chat-item.is-user {
  flex-direction: row-reverse;
}

.ms-chat-avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.56em;
  height: 1.56em;
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary);
  flex-shrink: 0;
}

.ms-chat-item.is-user .ms-chat-avatar {
  background: var(--primary);
  border-color: var(--primary-active);
  color: var(--bg-card);
}

.ms-chat-avatar svg {
  width: 0.88em;
  height: 0.88em;
}

.ms-chat-bubble {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 0.24em 0.48em;
  max-width: 86%;
  padding: 0.38em 0.66em;
  border-radius: var(--radius);
  background: var(--bg-card);
  border: 1px solid var(--border);
  box-shadow: var(--shadow-1);
}

.ms-chat-item.is-user .ms-chat-bubble {
  background: var(--primary-bg);
  border-color: var(--primary-border);
}

.ms-chat-role {
  font-size: 0.82em;
  font-weight: 600;
  color: var(--primary-active);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ms-chat-msg {
  font-size: 0.92em;
  color: var(--text-1);
  overflow-wrap: anywhere;
  word-break: break-word;
}

/* ============================================================
   6. TIMELINE：纵向阶段脉络时间线
   ============================================================ */
.ms-timeline-flow {
  position: relative;
  padding-left: 1.32em;
}

.ms-tl-rail {
  position: absolute;
  left: 0.44em;
  top: 0.65em;
  bottom: 0.65em;
  width: 2px;
  background: var(--border);
  border-radius: var(--radius-full);
  overflow: hidden;
}

.ms-tl-rail-fill {
  display: block;
  width: 100%;
  height: 100%;
  background: var(--primary);
  transform-origin: top center;
}

.ms-tl-list {
  display: flex;
  flex-direction: column;
  gap: 0.44em;
}

.ms-tl-item {
  position: relative;
  display: flex;
  align-items: center;
}

.ms-tl-node {
  position: absolute;
  left: -1.24em;
  width: 0.8em;
  height: 0.8em;
  border-radius: var(--radius-full);
  background: var(--bg-card);
  border: 1.5px solid var(--primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  box-shadow: 0 0 0 2px var(--primary-bg);
}

.ms-tl-item.tone-success .ms-tl-node {
  border-color: var(--success);
  box-shadow: 0 0 0 2px var(--success-bg);
}

.ms-tl-item.tone-warning .ms-tl-node {
  border-color: var(--warning);
  box-shadow: 0 0 0 2px var(--warning-bg);
}

.ms-tl-item.tone-danger .ms-tl-node {
  border-color: var(--error);
  box-shadow: 0 0 0 2px var(--error-bg);
}

.ms-tl-node-core {
  width: 0.34em;
  height: 0.34em;
  border-radius: var(--radius-full);
  background: var(--primary);
}
.ms-tl-item.tone-success .ms-tl-node-core {
  background: var(--success);
}
.ms-tl-item.tone-warning .ms-tl-node-core {
  background: var(--warning);
}
.ms-tl-item.tone-danger .ms-tl-node-core {
  background: var(--error);
}

.ms-tl-card {
  flex: 1 1 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 0.3em 0.55em;
  padding: 0.42em 0.68em;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
}

.ms-tl-item.step-0 .ms-tl-card {
  border-color: var(--primary-border);
  background: color-mix(in srgb, var(--primary-bg) 35%, var(--bg-card));
}

.ms-tl-label {
  font-weight: 600;
  color: var(--text-1);
  overflow-wrap: anywhere;
  word-break: break-word;
}

/* ============================================================
   极窄容器自适应（240px ~ 300px）：自动换行折列，零截断
   ============================================================ */
@container manual-scene (max-width: 300px) {
  .ms-board-grid {
    grid-template-columns: 1fr;
    gap: 0.42em;
  }

  .ms-board-card {
    flex-direction: row;
    flex-wrap: wrap;
    align-items: center;
    padding: 0.46em 0.6em;
    gap: 0.28em 0.5em;
  }

  .ms-board-accent {
    display: none;
  }

  .ms-board-meter {
    flex: 1 0 100%;
  }

  .ms-form-row {
    grid-template-columns: 1fr;
    gap: 0.22em;
  }
}

/* ============================================================
   4 秒单次引导动效编排（帧头 -> 指针移入点击 -> 水波扩散 -> 逐行反馈 -> 定格）
   playing=false 暂停；首次未播放 & prefers-reduced-motion 保持静态完整可见
   ============================================================ */
.ms-scene.is-animated .ms-topbar {
  animation: ms-bar-in 0.36s cubic-bezier(0.22, 1, 0.36, 1) 1 both;
}

.ms-scene.is-animated .ms-cursor {
  animation: ms-cursor-flight 3.55s cubic-bezier(0.25, 1, 0.35, 1) 1 both;
}

.ms-scene.is-animated .ms-action-pill {
  animation: ms-action-click 3.55s cubic-bezier(0.22, 1, 0.36, 1) 1 both;
}

.ms-scene.is-animated .ms-ripple-1 {
  animation: ms-water-ripple 0.85s cubic-bezier(0.16, 1, 0.3, 1) 1.16s 1 both;
}

.ms-scene.is-animated .ms-ripple-2 {
  animation: ms-water-ripple 0.95s cubic-bezier(0.16, 1, 0.3, 1) 1.3s 1 both;
}

/* 各场景逐行交错反馈（1.26s 点击触发后依次响应，2.6s 前后稳态定格） */
.ms-scene.is-animated .step-0 {
  animation: ms-row-feedback 2.4s cubic-bezier(0.22, 1, 0.36, 1) 1.24s 1 both;
}
.ms-scene.is-animated .step-1 {
  animation: ms-row-feedback 2.15s cubic-bezier(0.22, 1, 0.36, 1) 1.5s 1 both;
}
.ms-scene.is-animated .step-2 {
  animation: ms-row-feedback 1.9s cubic-bezier(0.22, 1, 0.36, 1) 1.76s 1 both;
}
.ms-scene.is-animated .step-3 {
  animation: ms-row-feedback 1.65s cubic-bezier(0.22, 1, 0.36, 1) 1.98s 1 both;
}

/* Board 进度条增长 */
.ms-scene.is-animated .ms-board-card.step-0 .ms-board-meter-fill {
  animation: ms-meter-grow 0.85s cubic-bezier(0.22, 1, 0.36, 1) 1.32s 1 both;
}
.ms-scene.is-animated .ms-board-card.step-1 .ms-board-meter-fill {
  animation: ms-meter-grow 0.85s cubic-bezier(0.22, 1, 0.36, 1) 1.56s 1 both;
}
.ms-scene.is-animated .ms-board-card.step-2 .ms-board-meter-fill {
  animation: ms-meter-grow 0.85s cubic-bezier(0.22, 1, 0.36, 1) 1.8s 1 both;
}

/* List 勾选笔迹绘入 */
.ms-scene.is-animated .ms-checkbox.is-checked .ms-check-stroke {
  animation: ms-check-draw 0.52s cubic-bezier(0.22, 1, 0.36, 1) 1.36s 1 both;
}

/* Form 输入框聚焦与光标轻闪定格 */
.ms-scene.is-animated .ms-form-input.is-focus-field {
  animation: ms-input-focus 2.1s ease-out 1.28s 1 both;
}
.ms-scene.is-animated .ms-caret {
  animation: ms-caret-pulse 1.8s steps(2, end) 1.28s 1 both;
}

/* Document 扫描高光掠过 */
.ms-scene.is-animated .ms-doc-sec.step-0 .ms-doc-sweep {
  animation: ms-doc-scan 0.78s ease-out 1.28s 1 both;
}
.ms-scene.is-animated .ms-doc-sec.step-1 .ms-doc-sweep {
  animation: ms-doc-scan 0.78s ease-out 1.54s 1 both;
}
.ms-scene.is-animated .ms-doc-sec.step-2 .ms-doc-sweep {
  animation: ms-doc-scan 0.78s ease-out 1.8s 1 both;
}

/* Timeline 纵向主轴推进与节点点亮 */
.ms-scene.is-animated .ms-tl-rail-fill {
  animation: ms-rail-grow 1.05s cubic-bezier(0.22, 1, 0.36, 1) 1.28s 1 both;
}
.ms-scene.is-animated .ms-tl-item.step-0 .ms-tl-node {
  animation: ms-node-pop 0.55s cubic-bezier(0.22, 1, 0.36, 1) 1.3s 1 both;
}
.ms-scene.is-animated .ms-tl-item.step-1 .ms-tl-node {
  animation: ms-node-pop 0.55s cubic-bezier(0.22, 1, 0.36, 1) 1.58s 1 both;
}
.ms-scene.is-animated .ms-tl-item.step-2 .ms-tl-node {
  animation: ms-node-pop 0.55s cubic-bezier(0.22, 1, 0.36, 1) 1.86s 1 both;
}

/* 暂停控制：冻结全部进行中动画 */
.ms-scene.is-animated.is-paused,
.ms-scene.is-animated.is-paused *,
.ms-scene.is-animated.is-paused *::before,
.ms-scene.is-animated.is-paused *::after {
  animation-play-state: paused !important;
}

@keyframes ms-bar-in {
  0% {
    opacity: 0.72;
    transform: translateY(-0.18em);
  }
  100% {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes ms-cursor-flight {
  0% {
    opacity: 0;
    transform: translate(1.05em, 0.92em) scale(1.04);
  }
  10% {
    opacity: 1;
    transform: translate(0.82em, 0.72em) scale(1.02);
  }
  26% {
    opacity: 1;
    transform: translate(0.18em, 0.2em) scale(1);
  }
  32% {
    opacity: 1;
    transform: translate(0, 0) scale(1);
  }
  35% {
    opacity: 1;
    transform: translate(-0.06em, -0.05em) scale(0.85);
  }
  40% {
    opacity: 1;
    transform: translate(0, 0) scale(1);
  }
  58%,
  100% {
    opacity: 0.95;
    transform: translate(0.22em, 0.2em) scale(0.96);
  }
}

@keyframes ms-action-click {
  0%,
  31% {
    background: var(--primary-bg);
    border-color: var(--primary);
    color: var(--primary-active);
    transform: scale(1);
    box-shadow: var(--shadow-1);
  }
  35% {
    background: var(--primary-active);
    border-color: var(--primary-active);
    color: var(--bg-card);
    transform: scale(0.95);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--primary) 28%, transparent);
  }
  42%,
  100% {
    background: var(--primary);
    border-color: var(--primary-active);
    color: var(--bg-card);
    transform: scale(1);
    box-shadow: 0 0 0 2px var(--primary-bg);
  }
}

@keyframes ms-water-ripple {
  0% {
    opacity: 0.92;
    transform: scale(0.55);
  }
  100% {
    opacity: 0;
    transform: scale(3.15);
  }
}

@keyframes ms-row-feedback {
  0% {
    opacity: 0.42;
    transform: translateY(0.28em);
  }
  26% {
    opacity: 1;
    transform: translateY(-0.03em);
  }
  42%,
  100% {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes ms-meter-grow {
  0% {
    transform: scaleX(0.22);
  }
  100% {
    transform: scaleX(1);
  }
}

@keyframes ms-check-draw {
  0% {
    stroke-dashoffset: 14;
  }
  100% {
    stroke-dashoffset: 0;
  }
}

@keyframes ms-input-focus {
  0% {
    border-color: var(--border);
    box-shadow: none;
  }
  28% {
    border-color: var(--primary);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--primary) 24%, transparent);
  }
  100% {
    border-color: var(--primary);
    box-shadow: 0 0 0 2px var(--primary-bg);
  }
}

@keyframes ms-caret-pulse {
  0%,
  30% {
    opacity: 1;
  }
  55% {
    opacity: 0.15;
  }
  80%,
  100% {
    opacity: 0.85;
  }
}

@keyframes ms-doc-scan {
  0% {
    opacity: 0;
    transform: translateX(-65%);
  }
  35% {
    opacity: 1;
  }
  100% {
    opacity: 0;
    transform: translateX(65%);
  }
}

@keyframes ms-rail-grow {
  0% {
    transform: scaleY(0.18);
  }
  100% {
    transform: scaleY(1);
  }
}

@keyframes ms-node-pop {
  0% {
    transform: scale(0.68);
  }
  55% {
    transform: scale(1.16);
  }
  100% {
    transform: scale(1);
  }
}

/* 减少动效偏好：直接呈现静态完整结果帧 */
@media (prefers-reduced-motion: reduce) {
  .ms-scene,
  .ms-scene *,
  .ms-scene *::before,
  .ms-scene *::after {
    animation: none !important;
    transition: none !important;
  }
}
</style>
