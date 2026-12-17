<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import AppModal from './AppModal.vue'
import ManualWalkthrough from './ManualWalkthrough.vue'
import { answerParts, chapterGroups, chapters, manualTitle, normalize, searchChapters, type ManualChapter } from '@/content/manualGuide'

const props = defineProps<{ open: boolean; screenScale?: boolean; initialTopic?: string }>()
const emit = defineEmits<{ (e: 'close'): void }>()
const search = ref('')
const searchInput = ref<HTMLInputElement | null>(null)
const article = ref<HTMLElement | null>(null)
const navList = ref<HTMLElement | null>(null)
const menuOpen = ref(false)
const active = ref(chapters.find(c => c.title === props.initialTopic) ?? chapters[0])
const matchedText = ref('')
const keyword = computed(() => normalize(search.value))
const matches = computed(() => searchChapters(search.value))
const groups = computed(() => keyword.value
  ? [{ name: '搜索结果 · ' + matches.value.length, items: matches.value }]
  : chapterGroups.map(name => ({
      name, items: chapters.filter(c => (c.demo?.group ?? '其他') === name)
    }))
)
const related = computed(() => (active.value.demo?.related ?? []).map(
  name => chapters.find(c => c.title === name)
).filter((ch): ch is ManualChapter => Boolean(ch)))

function revealTopic() {
  const list = navList.value
  const target = list?.querySelector<HTMLElement>('[aria-current="page"]')
  if (!list || !target) return
  const rect = target.getBoundingClientRect()
  const parent = list.getBoundingClientRect()
  if (rect.top < parent.top || rect.bottom > parent.bottom) {
    list.scrollTop += rect.top - parent.top - list.clientHeight / 3
  }
}

function choose(chapter: ManualChapter = active.value) {
  active.value = chapter
  matchedText.value = keyword.value
  search.value = ''
  menuOpen.value = false
  void nextTick(() => {
    if (article.value) article.value.scrollTop = 0
    article.value?.focus({ preventScroll: true })
    revealTopic()
  })
}

function toggleMenu() {
  menuOpen.value = !menuOpen.value
  void nextTick(() => {
    if (menuOpen.value) {
      revealTopic()
      searchInput.value?.focus({ preventScroll: true })
    } else {
      article.value?.focus({ preventScroll: true })
    }
  })
}

function firstResult(event: KeyboardEvent) {
  if (!event.isComposing && matches.value[0]) choose(matches.value[0])
}

function matchesQuestion(text: string) {
  return Boolean(matchedText.value && normalize(text).includes(matchedText.value))
}

onMounted(revealTopic)
</script>

<template>
  <AppModal
    :open="open"
    :title="manualTitle"
    width="1192px"
    :screen-scale="screenScale"
    dialog-class="user-manual-dialog"
    @close="emit('close')"
  >
    <div class="manual-shell" :class="{ 'show-directory': menuOpen }">
      <button type="button" class="compact-menu" :aria-expanded="menuOpen" @click="toggleMenu">
        <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M2 5h2m3 0h11M2 10h2m3 0h11M2 15h2m3 0h11"/></svg>
        {{ menuOpen ? '返回正文' : '目录与搜索' }}
        <span>{{ active.title }}</span>
      </button>

      <nav class="manual-nav" aria-label="使用手册目录">
        <div class="nav-search">
          <svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="8" cy="8" r="5.5"/><path d="m12 12 5 5"/></svg>
          <input
            ref="searchInput" v-model="search" type="search" placeholder="搜索模块或操作"
            aria-label="搜索手册" autocomplete="off" maxlength="80"
            @keydown.enter.prevent="firstResult"
            @input="navList?.scrollTo(0, 0)"
          />
        </div>
        <div ref="navList" class="nav-list">
          <div v-for="group in groups" :key="group.name" class="nav-group">
            <p class="group-title">
              {{ group.name }}
              <span v-if="group.name === chapterGroups[0]">共 {{ chapters.length }} 章</span>
            </p>
            <button
              v-for="chapter in group.items" :key="chapter.title"
              type="button" class="chapter-link" :aria-current="active.title === chapter.title ? 'page' : undefined"
              @click="choose(chapter)"
            >
              <span aria-hidden="true">{{ String(chapter.index + 1).padStart(2, '0') }}</span>
              {{ chapter.title }}
            </button>
          </div>
          <div v-if="!matches.length" class="manual-empty" role="status">
            没有匹配的章节。试试“待办”或“纪要”。
            <button type="button" class="btn btn-link" @click="search = ''; searchInput?.focus()">清空搜索</button>
          </div>
        </div>
      </nav>

      <article ref="article" class="manual-article" tabindex="-1" :aria-label="active.title">
        <header class="guide-header">
          <p v-if="active.demo" class="chapter-path">
            <svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="8"/><path d="m13.5 6.5-2 5-5 2 2-5z"/></svg>
            {{ active.demo.path }}
          </p>
          <h3>{{ active.title }}</h3>
          <p class="guide-intro">{{ active.intro }}</p>
        </header>

        <ManualWalkthrough v-if="active.demo" :key="active.title" :chapter="active" />
        <ol v-else class="plain-steps">
          <li v-for="step in active.steps" :key="step.title"><strong>{{ step.title }}</strong> {{ step.text }}</li>
        </ol>

        <aside v-if="active.note" class="manual-note">
          <svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="8"/><path d="M10 6.3v4.5m0 2.7v.2"/></svg>
          <p><strong>{{ active.note.label }}</strong>{{ active.note.text }}</p>
        </aside>

        <nav v-if="related.length" class="related" aria-label="关联章节">
          <strong>关联章节</strong>
          <button v-for="chapter in related" :key="chapter.title" type="button" @click="choose(chapter)">
            {{ chapter.title }}
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 8h11M9 4l4 4-4 4" /></svg>
          </button>
        </nav>

        <section v-if="active.details.length" :key="active.title + matchedText" class="manual-details" aria-label="常见问题">
          <h4>常见问题</h4>
          <details
            v-for="item in active.details" :key="item.question"
            :open="matchesQuestion(item.question + item.answers.join(''))"
          >
            <summary>{{ item.question }}</summary>
            <p v-for="line in item.answers" :key="line" :class="{ bullet: line.startsWith('- ') }">
              <template v-for="(part, i) in answerParts(line)" :key="i">
                <strong v-if="i % 2">{{ part }}</strong>
                <template v-else>{{ part }}</template>
              </template>
            </p>
          </details>
        </section>
      </article>
    </div>
  </AppModal>
</template>

<style>
dialog.native-dialog.user-manual-dialog[open] {
  height: min(56em, calc(100vh - 3rem));
  height: min(56em, calc(100dvh - 3rem));
  max-height: calc(100dvh - 1.5rem);
  overflow: hidden;
}
dialog.native-dialog.user-manual-dialog[open] > .modal-hd {
  padding: var(--sp-3) var(--sp-5);
  border-color: var(--border);
}
dialog.native-dialog.user-manual-dialog[open] > .modal-bd {
  display: flex;
  flex: 1;
  min-height: 0;
  max-height: none;
  padding: 0;
  overflow: hidden;
}
@media (max-height: 600px), (max-width: 720px) {
  dialog.native-dialog.user-manual-dialog[open] {
    height: calc(100dvh - 1.5rem);
  }
  dialog.native-dialog.user-manual-dialog[open] > .modal-hd {
    padding: var(--sp-2) var(--sp-3);
  }
}
</style>

<style scoped>
.manual-shell {
  display: grid;
  grid-template-columns: 16.5em minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
  min-width: 0;
  width: 100%;
  font-size: var(--fs-body);
  overflow-wrap: anywhere;
}
.manual-shell button { cursor: pointer; }
.manual-shell :is(button, input, summary):focus-visible {
  outline: 2px solid var(--primary-active);
  outline-offset: -2px;
}
.manual-shell :is(.compact-menu, .nav-search, .chapter-path, .manual-note, .related) svg {
  width: 1.25em;
  height: 1.25em;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
  flex: none;
}
.manual-nav {
  display: flex;
  min-height: 0;
  flex-direction: column;
  border-right: 1px solid var(--border);
  background: var(--bg-page);
}
.nav-search {
  position: relative;
  margin: var(--sp-4) var(--sp-3) var(--sp-2);
  font-size: var(--fs-sm);
}
.nav-search svg {
  position: absolute;
  left: .8em;
  top: 50%;
  transform: translateY(-50%);
  pointer-events: none;
  color: var(--text-2);
}
.nav-search input {
  width: 100%;
  padding: .62em .5em .62em 2.5em;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  color: var(--text-1);
}
.nav-search input::placeholder { color: var(--text-2); }
.nav-list, .manual-article {
  min-height: 0;
  min-width: 0;
  overflow: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
}
.nav-list { padding: 0 var(--sp-2) var(--sp-4) var(--sp-3); }
.group-title {
  display: flex;
  justify-content: space-between;
  font-size: var(--fs-xs);
  color: var(--text-2);
  font-weight: 600;
  padding: var(--sp-3) var(--sp-2) var(--sp-1);
  letter-spacing: .045em;
}
.group-title span { font-weight: 400; letter-spacing: normal; }
.nav-group + .nav-group { padding-top: var(--sp-1); }
.chapter-link, .related button, .compact-menu {
  display: flex;
  align-items: center;
  text-align: left;
  border: none;
  border-radius: var(--radius);
  background: transparent;
  line-height: var(--lh-normal);
}
.chapter-link {
  width: 100%;
  gap: .85em;
  padding: .5em .7em;
  min-height: var(--ctl-md);
  color: var(--text-1);
}
.chapter-link span {
  font-size: var(--fs-xs);
  color: var(--text-2);
  font-variant-numeric: tabular-nums;
}
.chapter-link:hover { background: var(--bg-card); }
.chapter-link[aria-current], .related button:hover {
  color: var(--primary-active);
  background: var(--primary-bg);
}
.chapter-link[aria-current] { font-weight: 600; box-shadow: inset 3px 0 var(--primary); }
.chapter-link[aria-current] span { color: inherit; }
.manual-empty { color: var(--text-2); padding: var(--sp-2); }
.manual-article {
  container: guide-article / inline-size;
  padding: var(--sp-5) var(--sp-6) var(--sp-6);
  outline: none;
}
.guide-header { margin-bottom: var(--sp-4); }
.chapter-path {
  display: flex;
  align-items: center;
  gap: .42em;
  color: var(--primary-active);
  font-size: var(--fs-sm);
  font-weight: 500;
}
.guide-header h3 {
  font-size: var(--fs-h1);
  letter-spacing: .012em;
  margin-block: var(--sp-2);
}
.guide-intro { line-height: 1.7; color: var(--text-2); }
.manual-note {
  display: flex;
  align-items: start;
  gap: var(--sp-2);
  border-radius: var(--radius);
  border: 1px solid var(--warning-border);
  background: var(--warning-bg);
  padding: var(--sp-3);
  font-size: var(--fs-sm);
  line-height: 1.7;
  margin-top: var(--sp-4);
  color: var(--text-1);
}
.manual-note svg { color: var(--text-1); margin-top: .2em; }
.manual-note strong { margin-right: .8em; }
.related {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  font-size: var(--fs-sm);
  gap: var(--sp-1) var(--sp-2);
  margin-block: var(--sp-3);
}
.related button {
  padding: .42em .6em;
  gap: .25em;
  color: var(--primary-active);
  min-height: var(--ctl-md);
}
.manual-details { padding-top: var(--sp-1); }
.manual-details h4 { font-size: var(--fs-h3); margin-bottom: var(--sp-2); }
.manual-details details { border-top: 1px solid var(--border); padding: var(--sp-3) 0; }
.manual-details summary {
  cursor: pointer;
  color: var(--text-1);
  font-weight: 500;
  line-height: 1.65;
}
.manual-details summary::marker { color: var(--primary-active); }
.manual-details summary:hover, .manual-details details[open] summary { color: var(--primary-active); }
.manual-details p { margin: .6em 0 0 1.25em; color: var(--text-2); line-height: 1.85; max-width: 59em; }
.manual-details strong { color: var(--text-1); font-weight: 600; }
.bullet { padding-left: 1em; position: relative; }
.bullet::before { content: '•'; position: absolute; left: 0; color: var(--primary-active); }
.plain-steps { list-style: decimal; margin-left: 2em; }
.compact-menu { display: none; }
@media (max-width: 61rem) {
  .manual-shell { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto minmax(0, 1fr); }
  .compact-menu {
    display: flex;
    font-weight: 600;
    padding: .56em var(--sp-3);
    background: var(--primary-bg);
    color: var(--primary-active);
    font-size: var(--fs-sm);
    gap: var(--sp-2);
    border-radius: 0;
  }
  .compact-menu span { margin-left: auto; color: var(--text-2); font-weight: 400; }
  .manual-shell:not(.show-directory) .manual-nav, .show-directory .manual-article { display: none; }
  .manual-nav { border: none; }
  .manual-article { padding: var(--sp-4); }
}
@media (max-width: 32rem) {
  .manual-article { padding: var(--sp-3); }
  .related { gap: var(--sp-1); }
  .related strong { width: 100%; }
}
</style>
