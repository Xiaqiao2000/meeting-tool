<script setup lang="ts">
import { useAppStore } from '@/stores/app'

const { state } = useAppStore()
</script>

<template>
  <div class="toast-stack" role="status" aria-live="polite">
    <div
      v-for="item in state.toasts"
      :key="item.id"
      class="toast-item"
      :class="{
        'toast-error': item.type === 'error',
        'toast-success': item.type === 'success'
      }"
    >
      <span>{{ item.text }}</span>
    </div>
  </div>
</template>
