<script setup lang="ts">
import { flashMessage } from '../utils/flash'
</script>

<template>
  <Transition name="flash-fade">
    <div
      v-if="flashMessage"
      class="fixed bottom-6 left-1/2 z-[100] -translate-x-1/2 max-w-lg px-3 py-1.5 rounded-md shadow-lg border text-[11px] leading-snug pointer-events-none"
      :class="{
        'bg-teal-950/95 border-teal-700/60 text-teal-100': flashMessage.kind === 'info',
        'bg-amber-950/95 border-amber-700/60 text-amber-100': flashMessage.kind === 'warning',
        'bg-red-950/95 border-red-800/60 text-red-100': flashMessage.kind === 'error',
      }"
      role="status"
    >
      {{ flashMessage.text }}
    </div>
  </Transition>
</template>

<style scoped>
.flash-fade-enter-active,
.flash-fade-leave-active {
  transition: opacity 0.2s ease, transform 0.2s ease;
}
.flash-fade-enter-from,
.flash-fade-leave-to {
  opacity: 0;
  transform: translate(-50%, 6px);
}
</style>
