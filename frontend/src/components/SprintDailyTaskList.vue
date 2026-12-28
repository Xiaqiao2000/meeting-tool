<script setup lang="ts">
import { computed, ref } from 'vue'
import type { SprintDailyBucket, SprintTaskItem } from '@/api/types'
import { itemKindLabel, riskMeta } from '@/utils/sprintGantt'

const props = withDefaults(
  defineProps<{
    items: SprintTaskItem[]
    showProject?: boolean
    onlyRisk?: boolean
    showYesterdayDone?: boolean
    busyIds?: Set<string>
  }>(),
  {
    showProject: false,
    onlyRisk: false,
    showYesterdayDone: false
  }
)

const emit = defineEmits<{
  (e: 'quick-toggle', item: SprintTaskItem): void
  (e: 'edit-item', item: SprintTaskItem): void
}>()

const showLater = ref(false)
const showDoneExpanded = ref(false)

interface BucketSpec {
  key: SprintDailyBucket
  title: string
  tone: string
  collapsible?: boolean
}

const BUCKETS: BucketSpec[] = [
  { key: 'overdue', title: '🔴 已逾期（须立即处理）', tone: 'tone-red' },
  { key: 'blocked', title: '🟠 阻塞卡点（需协调推进）', tone: 'tone-orange' },
  { key: 'today', title: '🟡 今日 / 临期重点关注', tone: 'tone-yellow' },
  { key: 'later', title: '🟢 后续排期', tone: 'tone-green', collapsible: true },
  { key: 'yesterday_done', title: '⚪ 昨/今日已完成', tone: 'tone-done', collapsible: true }
]

const filteredItems = computed(() => {
  if (!props.onlyRisk) return props.items
  return props.items.filter(
    (i) =>
      i.risk_level === 'red' ||
      i.risk_level === 'orange' ||
      i.risk_level === 'yellow' ||
      (!i.done && !i.has_schedule)
  )
})

const groupedBuckets = computed(() => {
  const map = new Map<SprintDailyBucket, SprintTaskItem[]>()
  for (const b of BUCKETS) map.set(b.key, [])
  for (const item of filteredItems.value) {
    if (item.daily_bucket === 'done') continue
    if (item.daily_bucket === 'yesterday_done' && props.onlyRisk) continue
    const list = map.get(item.daily_bucket)
    if (list) list.push(item)
  }
  return BUCKETS.map((b) => ({
    ...b,
    rows: map.get(b.key) || []
  })).filter((b) => b.rows.length > 0)
})

function isBucketOpen(bucket: BucketSpec, count: number): boolean {
  if (bucket.key === 'yesterday_done') return props.showYesterdayDone || showDoneExpanded.value
  if (bucket.key === 'later') return showLater.value || count <= 5
  return true
}

function toggleBucket(key: SprintDailyBucket) {
  if (key === 'later') showLater.value = !showLater.value
  if (key === 'yesterday_done') showDoneExpanded.value = !showDoneExpanded.value
}
</script>

<template>
  <div class="sdl-root">
    <div v-if="groupedBuckets.length === 0" class="sdl-empty">
      {{ onlyRisk ? '当前无红/橙/黄风险任务，进展健康。' : '当前暂无待过任务。' }}
    </div>

    <div v-for="bucket in groupedBuckets" :key="bucket.key" class="sdl-bucket" :class="bucket.tone">
      <div
        class="sdl-bucket-hd"
        :class="{ 'is-clickable': bucket.collapsible }"
        @click="bucket.collapsible && toggleBucket(bucket.key)"
      >
        <div class="sdl-bucket-title">
          <span>{{ bucket.title }}</span>
          <span class="sdl-bucket-cnt t-num">{{ bucket.rows.length }}</span>
        </div>
        <button
          v-if="bucket.collapsible"
          type="button"
          class="btn btn-text btn-sm"
          @click.stop="toggleBucket(bucket.key)"
        >
          {{ isBucketOpen(bucket, bucket.rows.length) ? '收起' : `展开 (${bucket.rows.length})` }}
        </button>
      </div>

      <div v-if="isBucketOpen(bucket, bucket.rows.length)" class="sdl-list">
        <div
          v-for="item in bucket.rows"
          :key="item.id"
          class="sdl-item"
          :class="{ 'is-done': item.done }"
        >
          <div class="sdl-item-main">
            <div class="sdl-item-top">
              <span
                class="sdl-risk-dot"
                :style="{ backgroundColor: riskMeta(item.risk_level).barBg }"
              />
              <span
                v-if="item.plan"
                class="sdl-plan-pill"
                :class="item.plan === 'short' ? 'plan-short' : 'plan-long'"
              >
                {{ itemKindLabel(item) }}
              </span>
              <span class="sdl-item-title">{{ item.title }}</span>
              <span v-if="item.jira_key" class="tag tag-processing t-num">{{ item.jira_key }}</span>
              <span v-if="!item.has_schedule && !item.done" class="sdl-unsched-pill">未设截止日</span>
            </div>

            <div class="sdl-item-sub">
              <span v-if="showProject" class="sdl-meta-chip">
                项目：<b>{{ item.project_name }}</b>
              </span>
              <span class="sdl-meta-chip">
                {{ item.event_id ? '事件' : '里程碑' }}：{{ item.group_title }}
              </span>
              <span class="sdl-meta-chip">
                负责人：<b>{{ item.assignee_name || item.assignee }}</b>
                <span
                  v-if="item.assignee_overloaded && !item.done"
                  class="sdl-overload-tag"
                  :title="`${item.assignee_name}近3天并行${item.assignee_load_count}项`"
                >
                  ⚡并行{{ item.assignee_load_count }}
                </span>
              </span>
              <span class="sdl-meta-chip t-num">
                截止：{{ item.end_date || '未设置' }}
              </span>
              <span v-if="item.overdue_days > 0" class="sdl-reason-red">
                逾期 {{ item.overdue_days }} 天
              </span>
              <span v-if="item.block_reason && !item.done" class="sdl-reason-orange">
                阻塞：{{ item.block_reason }}
              </span>
              <span
                v-for="(r, idx) in item.risk_reasons.filter(
                  (x) => !x.startsWith('已逾期') && !x.startsWith('阻塞：') && x !== '未设截止日期'
                )"
                :key="idx"
                class="sdl-reason-note"
              >
                {{ r }}
              </span>
            </div>
          </div>

          <div class="sdl-item-actions">
            <button
              v-if="item.can_toggle"
              type="button"
              class="btn btn-sm"
              :class="item.done ? '' : 'btn-done-action'"
              :disabled="busyIds?.has(item.id)"
              @click="emit('quick-toggle', item)"
            >
              {{ item.done ? '取消完成' : '✓ 完成' }}
            </button>
            <button
              v-if="item.can_edit"
              type="button"
              class="btn btn-sm btn-primary-outline"
              @click="emit('edit-item', item)"
            >
              改期 / 阻塞
            </button>
            <button
              v-else
              type="button"
              class="btn btn-sm"
              @click="emit('edit-item', item)"
            >
              详情
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.sdl-root {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.sdl-empty {
  padding: 20px 14px;
  text-align: center;
  font-size: var(--fs-sm);
  color: var(--text-3);
  border: 1px dashed var(--border);
  border-radius: var(--radius);
}

.sdl-bucket {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
  background: var(--bg-card);
}

.sdl-bucket.tone-red { border-left: 3px solid #ff4d4f; }
.sdl-bucket.tone-orange { border-left: 3px solid #fa8c16; }
.sdl-bucket.tone-yellow { border-left: 3px solid #faad14; }
.sdl-bucket.tone-green { border-left: 3px solid #52c41a; }
.sdl-bucket.tone-done { border-left: 3px solid #c9cdd4; }

.sdl-bucket-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 12px;
  background: var(--bg-page);
  border-bottom: 1px solid var(--border-2);
}

.sdl-bucket-hd.is-clickable {
  cursor: pointer;
}

.sdl-bucket-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}

.sdl-bucket-cnt {
  padding: 1px 7px;
  border-radius: var(--radius-full);
  background: #ffffff;
  border: 1px solid var(--border);
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.sdl-list {
  display: flex;
  flex-direction: column;
}

.sdl-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border-2);
}

.sdl-item:last-child {
  border-bottom: none;
}

.sdl-item:hover {
  background: #f9fbff;
}

.sdl-item.is-done .sdl-item-title {
  text-decoration: line-through;
  color: var(--text-3);
}

.sdl-item-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}

.sdl-item-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.sdl-risk-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}

.sdl-plan-pill {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 3px;
  font-weight: 600;
}

.plan-short {
  background: #fff7e6;
  color: #d46b08;
  border: 1px solid #ffd591;
}

.plan-long {
  background: #e6f4ff;
  color: #0958d9;
  border: 1px solid #91caff;
}

.sdl-item-title {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
}

.sdl-unsched-pill {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 3px;
  background: #fffbe6;
  border: 1px solid #ffe58f;
  color: #ad8b00;
}

.sdl-item-sub {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.sdl-meta-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.sdl-overload-tag {
  padding: 0 5px;
  border-radius: var(--radius-full);
  background: #fff1f0;
  color: #cf1322;
  font-weight: 700;
  font-size: 11px;
}

.sdl-reason-red {
  color: #cf1322;
  font-weight: 600;
}

.sdl-reason-orange {
  color: #d46b08;
  font-weight: 600;
}

.sdl-reason-note {
  padding: 1px 6px;
  border-radius: 3px;
  background: #fffbe6;
  color: #ad8b00;
}

.sdl-item-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.btn-done-action {
  background: #f6ffed;
  border-color: #b7eb8f;
  color: #237804;
  font-weight: 600;
}

.btn-done-action:hover {
  background: #d9f7be;
  border-color: #73d13d;
}

.btn-primary-outline {
  background: #f0f7ff;
  border-color: #91caff;
  color: #0958d9;
  font-weight: 500;
}

.btn-primary-outline:hover {
  background: #e6f4ff;
  border-color: #1677ff;
}
</style>
