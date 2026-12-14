<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import AppModal from '@/components/AppModal.vue'
import manualMarkdown from '@/content/使用手册.md?raw'

const props = withDefaults(
  defineProps<{
    open: boolean
    screenScale?: boolean
  }>(),
  {
    screenScale: false
  }
)

const emit = defineEmits<{
  (e: 'close'): void
}>()

// The bundled guide contains one title, then sections of plain paragraphs.
const [titleBlock = '', ...sectionBlocks] = manualMarkdown.trim().split(/^## /m)
const title = titleBlock.replace(/^# /, '').trim()
const sections = sectionBlocks.map((block, index) => {
  const [heading = '', ...paragraphs] = block.trim().split(/\r?\n\s*\r?\n/)
  return { id: `manual-sec-${index + 1}`, heading, paragraphs }
})
const contentRef = ref<HTMLElement | null>(null)

watch(
  () => props.open,
  (val) => {
    if (!val) return
    void nextTick(() => {
      const container = contentRef.value
      const scrollHost = container?.closest<HTMLElement>('.modal-bd')
      if (scrollHost) scrollHost.scrollTop = 0
      container?.focus({ preventScroll: true })
    })
  }
)

function scrollToSection(id: string) {
  const container = contentRef.value
  if (!container) return
  const target = container.querySelector<HTMLElement>(`[data-manual-section="${id}"]`)
  if (target) {
    target.focus({ preventScroll: true })
    target.scrollIntoView({ block: 'start' })
  }
}
</script>

<template>
  <AppModal
    :open="open"
    :title="title"
    width="760px"
    :screen-scale="screenScale"
    dialog-class="user-manual-dialog"
    @close="emit('close')"
  >
    <div class="manual-shell">
      <nav
        v-if="sections.length > 1"
        class="manual-toc"
        aria-label="使用手册目录"
      >
        <button
          v-for="sec in sections"
          :key="sec.id"
          type="button"
          class="manual-toc-btn"
          @click="scrollToSection(sec.id)"
        >
          {{ sec.heading }}
        </button>
      </nav>

      <article
        ref="contentRef"
        class="manual-article"
        tabindex="0"
        aria-label="使用手册正文"
      >
        <section
          v-for="sec in sections"
          :key="sec.id"
          class="manual-section"
        >
          <h3 class="manual-h2" :data-manual-section="sec.id" tabindex="-1">{{ sec.heading }}</h3>
          <p
            v-for="(para, idx) in sec.paragraphs"
            :key="`${sec.id}-p-${idx}`"
            class="manual-p"
          >
            {{ para }}
          </p>
        </section>
      </article>
    </div>

    <template #footer>
      <button type="button" class="btn btn-primary" @click="emit('close')">
        关闭
      </button>
    </template>
  </AppModal>
</template>

<style scoped>
.manual-shell {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  min-height: 0;
}

.manual-toc {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  padding-bottom: var(--sp-3);
  border-bottom: 1px solid var(--border-2);
}

.manual-toc-btn {
  border: 1px solid var(--border);
  background: var(--bg-page);
  color: var(--text-2);
  border-radius: var(--radius-sm);
  padding: 0.25em 0.7em;
  font-size: var(--fs-xs);
  line-height: 1.4;
  cursor: pointer;
  white-space: nowrap;
  transition: color 0.15s ease, border-color 0.15s ease, background 0.15s ease;
}

.manual-toc-btn:hover {
  color: var(--primary);
  border-color: var(--primary-border);
  background: var(--primary-bg);
}

.manual-toc-btn:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 1px;
}

.manual-article {
  outline: none;
}

.manual-article:focus-visible {
  outline: 2px solid var(--primary-border);
  outline-offset: 4px;
  border-radius: var(--radius-sm);
}

.manual-section {
  scroll-margin-top: var(--sp-3);
}

.manual-section + .manual-section {
  margin-top: var(--sp-4);
  padding-top: var(--sp-4);
  border-top: 1px solid var(--border-2);
}

.manual-h2 {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.4;
}

.manual-p {
  margin: 0;
  font-size: var(--fs-body);
  color: var(--text-2);
  line-height: 1.75;
  white-space: pre-line;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.manual-p + .manual-p {
  margin-top: var(--sp-2);
}
</style>
