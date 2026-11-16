<script setup lang="ts">
defineProps<{ state: 'idle' | 'saving' | 'error' }>()
</script>

<template>
  <!-- `relative` is required: the sr-only text below is position:absolute.
       Without a positioned ancestor it anchors to the page, escapes the
       sidebar's scroll clipping, and makes the whole page scroll. -->
  <span
    role="status"
    aria-live="polite"
    class="relative inline-flex h-3 w-5 shrink-0 items-center justify-center text-gray-500"
    :title="state === 'saving' ? 'Saving changes…' : state === 'error' ? 'Not saved. Edit or leave the field to retry.' : undefined"
  >
    <span v-if="state === 'saving'" class="inline-flex items-center gap-[3px]" aria-hidden="true">
      <span v-for="dot in 3" :key="dot" class="save-dot" />
    </span>
    <span v-else-if="state === 'error'" class="text-[10px] text-amber-500/80" aria-hidden="true">!</span>
    <span class="sr-only">{{ state === 'saving' ? 'Saving changes' : state === 'error' ? 'Changes not saved' : '' }}</span>
  </span>
</template>

<style scoped>
.save-dot {
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: currentColor;
  animation: save-wave 900ms ease-in-out infinite;
}
.save-dot:nth-child(2) { animation-delay: 120ms; }
.save-dot:nth-child(3) { animation-delay: 240ms; }

@keyframes save-wave {
  0%, 60%, 100% { transform: translateY(0); opacity: 0.4; }
  30% { transform: translateY(-3px); opacity: 1; }
}

@media (prefers-reduced-motion: reduce) {
  .save-dot { animation: none; opacity: 0.7; }
}
</style>
