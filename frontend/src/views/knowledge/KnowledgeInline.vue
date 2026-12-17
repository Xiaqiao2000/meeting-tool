<script setup lang="ts">
type Token = { type: 'text' | 'code' | 'strong'; text: string }

defineProps<{ content: Token[] }>()
</script>

<template>
  <component
    v-for="(token, i) in content"
    :key="i"
    :is="token.type === 'code' ? 'code' : token.type === 'strong' ? 'strong' : 'span'"
    :class="{ 'md-inline-code': token.type === 'code' }"
  >
    {{ token.text }}
  </component>
</template>

<style scoped>
.md-inline-code {
  padding: 1px 5px;
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--border);
  font-family: var(--font-num);
  font-size: 0.92em;
}
</style>
