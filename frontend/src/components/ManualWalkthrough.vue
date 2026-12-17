<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import type { ManualChapter } from '@/content/manualGuide'
import ManualScene from './ManualScene.vue'

const props = defineProps<{ chapter: ManualChapter }>()
const player = ref<HTMLElement | null>(null)
const reduced = window.matchMedia('(prefers-reduced-motion: reduce)')
const step = ref(0)
const frame = computed(() => props.chapter.demo.frames[step.value])
const playing = ref(false)
const finished = ref(false)
const started = ref(false)
const controlsLabel = computed(() => playing.value ? '暂停' : finished.value ? '重播' : started.value ? '继续' : '播放演示')
const stepDuration = 4000
let timer: number | undefined
let visibility: IntersectionObserver | undefined
let remaining = stepDuration
let deadline = 0

function schedule() {
  deadline = performance.now() + remaining
  timer = window.setTimeout(() => {
    remaining = stepDuration
    if (step.value + 1 < props.chapter.steps.length) {
      step.value++
      schedule()
    } else {
      finished.value = true
      playing.value = false
    }
  }, remaining)
}

function pause() {
  if (!playing.value) return
  window.clearTimeout(timer)
  remaining = Math.max(0, deadline - performance.now())
  playing.value = false
}

function play() {
  if (finished.value) step.value = 0
  finished.value = false
  started.value = playing.value = true
  schedule()
}

function selectStep(index: number) {
  if (index === step.value) return pause()
  pause()
  finished.value = false
  started.value = false
  remaining = stepDuration
  step.value = index
}

function pauseWhenHidden() {
  if (document.hidden || reduced.matches) pause()
}

onMounted(() => {
  if (!reduced.matches && !document.hidden) play()
  if (player.value) {
    visibility = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) pause()
    })
    visibility.observe(player.value)
  }
  document.addEventListener('visibilitychange', pauseWhenHidden)
  reduced.addEventListener('change', pauseWhenHidden)
})

onBeforeUnmount(() => {
  window.clearTimeout(timer)
  visibility?.disconnect()
  document.removeEventListener('visibilitychange', pauseWhenHidden)
  reduced.removeEventListener('change', pauseWhenHidden)
})
</script>

<template>
  <section class="walkthrough" aria-label="操作演示与步骤">
    <div ref="player" class="player">
      <div class="stage">
        <ManualScene :key="step" :frame="frame" :playing="playing" />
      </div>
      <div class="player-bar">
        <button type="button" class="play" @click="playing ? pause() : play()">
          <svg viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
            <path v-if="playing" d="M5 3h3.4v14H5zM11.6 3H15v14h-3.4z" />
            <path v-else-if="finished" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" d="M3 4v5h5M3.4 8a7 7 0 1 1 1.3 6.5" />
            <path v-else d="M5 2.8v14.4L17 10z" />
          </svg>
          {{ controlsLabel }}
        </button>
        <span class="clip-counter">{{ step + 1 }} / {{ chapter.steps.length }}</span>
        <span class="sample-label">示例数据</span>
        <div class="play-steps">
          <button type="button" aria-label="上一步" title="上一步" :disabled="step === 0" @click="selectStep(step - 1)">
            <svg viewBox="0 0 20 20" aria-hidden="true"><path d="m12.5 4.5-5.5 5.5 5.5 5.5" /></svg>
          </button>
          <button type="button" aria-label="下一步" title="下一步" :disabled="step === chapter.steps.length - 1" @click="selectStep(step + 1)">
            <svg viewBox="0 0 20 20" aria-hidden="true"><path d="m7.5 4.5 5.5 5.5-5.5 5.5" /></svg>
          </button>
        </div>
      </div>
    </div>
    <ol class="steps" aria-label="选择步骤查看演示">
      <li v-for="(item, i) in chapter.steps" :key="item.title">
        <button
          type="button" class="step" :aria-current="i === step ? 'step' : undefined"
          @click="selectStep(i)"
        >
          <span class="step-no">{{ i + 1 }}</span>
          <span>
            <strong>{{ item.title }}</strong>
            <span class="step-copy">{{ item.text }}</span>
          </span>
        </button>
      </li>
    </ol>
  </section>
</template>

<style scoped>
.walkthrough {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: var(--sp-4);
}
.player {
  align-self: start;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  min-width: 0;
}
.stage {
  border-radius: var(--radius-lg) var(--radius-lg) 0 0;
  padding: var(--sp-4);
  display: grid;
  align-content: center;
  background: var(--primary-bg);
  min-height: 16.9em;
}
.player-bar, .play, .play-steps, .play-steps button {
  display: flex;
  align-items: center;
}
.player-bar {
  font-size: var(--fs-sm);
  padding: var(--sp-2) var(--sp-3);
  gap: var(--sp-2);
  flex-wrap: wrap;
  color: var(--text-2);
}
button {
  background: none;
  border: 0;
  border-radius: var(--radius);
  cursor: pointer;
  color: inherit;
  line-height: var(--lh-normal);
}
.play {
  gap: var(--sp-1);
  color: var(--primary-active);
  font-weight: 600;
  min-height: var(--ctl-md);
  padding-inline: var(--sp-1);
}
.player-bar svg { width: 1.25em; height: 1.25em; }
.clip-counter { font-variant-numeric: tabular-nums; }
.sample-label { margin-left: auto; font-size: var(--fs-xs); }
.play-steps { gap: var(--sp-1); }
.play-steps svg {
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.play-steps button { min-width: var(--ctl-md); min-height: var(--ctl-md); justify-content: center; }
.play-steps button:disabled { color: var(--text-4); cursor: default; }
button:enabled:hover { background: var(--bg-hover); color: var(--primary-active); }
button:focus-visible { outline: 2px solid var(--primary-active); outline-offset: 1px; }
.steps {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: var(--sp-1);
  min-width: 0;
}
.step {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: start;
  width: 100%;
  text-align: left;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  color: var(--text-1);
  border: 1px solid transparent;
  overflow-wrap: anywhere;
}
.step-no {
  display: grid;
  place-content: center;
  font-size: var(--fs-sm);
  font-weight: 600;
  border-radius: 50%;
  width: 1.75em;
  height: 1.75em;
  color: var(--text-2);
  background: var(--border-2);
  font-variant-numeric: tabular-nums;
}
.step-copy {
  display: block;
  color: var(--text-2);
  font-size: var(--fs-sm);
  margin-top: var(--sp-1);
  line-height: 1.65;
}
.step[aria-current] {
  background: var(--primary-bg);
  color: var(--primary-active);
  border-color: var(--primary-border);
}
.step[aria-current] .step-no { color: var(--bg-card); background: var(--primary-active); }
@container guide-article (max-width: 40rem) {
  .walkthrough { grid-template-columns: minmax(0, 1fr); gap: var(--sp-2); }
  .player { width: 100%; max-width: 38rem; justify-self: center; }
  .stage { padding: var(--sp-3); min-height: auto; }
}
@media (max-height: 30rem) {
  .player { display: flex; flex-direction: column; }
  .player-bar { order: -1; padding-block: var(--sp-1); }
  .stage {
    padding: var(--sp-2);
    min-height: auto;
    border-radius: 0 0 var(--radius-lg) var(--radius-lg);
  }
}
@container guide-article (max-width: 21rem) {
  .stage { padding: var(--sp-2); }
  .player-bar { padding-inline: var(--sp-1); gap: var(--sp-1); }
  .sample-label { display: none; }
  .play-steps { margin-left: auto; }
  .step { padding: var(--sp-2); }
}
</style>
