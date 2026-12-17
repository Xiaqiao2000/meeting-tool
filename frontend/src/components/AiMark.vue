<script setup lang="ts">
defineProps<{ busy?: boolean; local?: boolean }>()
</script>

<template>
  <svg
    class="ai-mark" :class="{ 'is-busy': busy }"
    width="16" height="16" viewBox="0 0 24 24"
    fill="none" stroke="currentColor" stroke-width="1.8"
    stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"
  >
    <template v-if="busy">
      <circle cx="12" cy="12" r="9" opacity=".25" />
      <path d="M12 3a9 9 0 0 1 9 9" />
    </template>
    <template v-else-if="local">
      <rect x="5" y="3" width="14" height="18" rx="2" />
      <path d="M9 8h6m-6 4h6m-6 4h4" />
    </template>
    <template v-else>
      <path d="M10 3.5c1 5.8 2.4 7.2 8 8.5-5.6 1.3-7 2.7-8 8.5-1-5.8-2.4-7.2-8-8.5 5.6-1.3 7-2.7 8-8.5Z" />
      <path d="M19 2v5m-2.5-2.5h5M19 17v4m-2-2h4" />
    </template>
  </svg>
</template>

<style scoped>
.ai-mark { flex: none; width: 1.15em; height: 1.15em; vertical-align: -0.18em; }
@media (prefers-reduced-motion: no-preference) {
  .is-busy { animation: ai-spin .85s linear infinite; }
}
@keyframes ai-spin { to { transform: rotate(360deg); } }
</style>
