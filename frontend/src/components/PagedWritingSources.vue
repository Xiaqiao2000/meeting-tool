<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { WritingCitation } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import CompactPagination from './CompactPagination.vue'

const props = defineProps<{ sources: WritingCitation[] }>()
const search = ref('')
const filtered = computed(() => {
  const term = search.value.trim().toLowerCase()
  return term ? props.sources.filter(s => [s.title, s.subtitle].some(v => v?.toLowerCase().includes(term))) : props.sources
})
const { page, pageSize, items, total, resetPage } = useClientPagination(filtered, 10)
watch(() => props.sources, () => {
  search.value = ''
  resetPage()
})
watch(search, resetPage)
</script>

<template>
  <input
    v-if="sources.length > 10" v-model="search" class="input source-search" type="search"
    placeholder="按项目、标题或状态查找来源" aria-label="查找关联来源"
  />
  <slot v-if="items.length" :items="items" />
  <p v-else class="t-sm t-2">没有匹配的来源，请换个关键词。</p>
  <CompactPagination v-model:page="page" :page-size="pageSize" :total="total" unit="条来源" compact />
</template>

<style scoped>
.source-search {
  width: 100%;
  min-width: 0;
  margin: 8px 0 4px;
  font-size: var(--fs-sm);
}
</style>
