<script setup lang="ts">
import { ref } from 'vue'
import { usePipelineStore } from '../stores/pipeline'
import SaveIndicator from './SaveIndicator.vue'

const pipeline = usePipelineStore()

const accOpen = ref(true)
const additionalOpen = ref(true)
const finalOpen = ref(true)
</script>

<template>
  <div class="flex flex-col flex-shrink-0 p-4">
    <!-- job posting -->
    <label class="text-xs text-gray-500 mb-1 uppercase tracking-wider">Job Posting</label>
    <textarea
      v-model="pipeline.jobPosting"
      placeholder="Paste job description here…"
      class="min-h-[160px] max-h-[480px] resize-y bg-gray-800/60 border border-gray-700 rounded-lg p-3 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:ring-1 focus:ring-blue-500"
    />

    <!-- ACC -->
    <div class="flex items-center justify-between gap-2 mt-3 mb-1">
      <div class="flex items-center gap-2 min-w-0">
        <label for="additional-context" class="text-xs text-gray-500 uppercase tracking-wider truncate">Additional Context (ACC)</label>
        <SaveIndicator :state="pipeline.accSaveState" />
        <span
          v-if="!accOpen && pipeline.acc.trim()"
          class="text-[10px] text-gray-500"
          title="Section has content"
        >•</span>
      </div>
      <button
        type="button"
        aria-controls="additional-context"
        :aria-expanded="accOpen"
        :aria-label="accOpen ? 'Minimize Additional Context' : 'Maximize Additional Context'"
        :title="accOpen ? 'Minimize Additional Context' : 'Maximize Additional Context'"
        class="flex size-5 shrink-0 items-center justify-center rounded text-gray-400 hover:bg-gray-800 hover:text-gray-200 cursor-pointer transition-colors focus-visible:ring-2 focus-visible:ring-blue-500"
        @click="accOpen = !accOpen"
      >
        <svg aria-hidden="true" class="size-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path :d="accOpen ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'" />
        </svg>
      </button>
    </div>
    <textarea
      v-show="accOpen"
      id="additional-context"
      v-model="pipeline.acc"
      placeholder="Optional extra context for the LLM…"
      @blur="pipeline.flushSessionText()"
      class="min-h-[120px] max-h-[400px] resize-y bg-gray-800/60 border border-gray-700 rounded-lg p-3 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:ring-1 focus:ring-blue-500"
    />

    <!-- additional instructions (saved on the session, like ACC) -->
    <div class="flex items-center justify-between gap-2 mt-3 mb-1">
      <div class="flex items-center gap-2 min-w-0">
        <label for="additional-instructions" class="text-xs text-gray-500 uppercase tracking-wider truncate">Additional Instructions</label>
        <SaveIndicator :state="pipeline.additionalInstructionsSaveState" />
        <span
          v-if="!additionalOpen && pipeline.additionalInstructions.trim()"
          class="text-[10px] text-gray-500"
          title="Section has content"
        >•</span>
      </div>
      <button
        type="button"
        aria-controls="additional-instructions"
        :aria-expanded="additionalOpen"
        :aria-label="additionalOpen ? 'Minimize Additional Instructions' : 'Maximize Additional Instructions'"
        :title="additionalOpen ? 'Minimize Additional Instructions' : 'Maximize Additional Instructions'"
        class="flex size-5 shrink-0 items-center justify-center rounded text-gray-400 hover:bg-gray-800 hover:text-gray-200 cursor-pointer transition-colors focus-visible:ring-2 focus-visible:ring-blue-500"
        @click="additionalOpen = !additionalOpen"
      >
        <svg aria-hidden="true" class="size-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path :d="additionalOpen ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'" />
        </svg>
      </button>
    </div>
    <textarea
      v-show="additionalOpen"
      id="additional-instructions"
      v-model="pipeline.additionalInstructions"
      placeholder="Optional. Saved with this session. Sent with every resume LLM call, including page-fit retries. Cover letters have their own box."
      @blur="pipeline.flushSessionText()"
      class="min-h-[100px] max-h-[320px] resize-y bg-gray-800/60 border border-gray-700 rounded-lg p-3 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:ring-1 focus:ring-blue-500"
    />

    <!-- final instructions (run-only; not saved; appended last to the prompt) -->
    <div class="flex items-center justify-between gap-2 mt-3 mb-1">
      <div class="flex items-baseline gap-1.5 min-w-0">
        <label for="final-instructions" class="text-xs text-gray-500 uppercase tracking-wider truncate">Final Instructions</label>
        <span class="normal-case tracking-normal text-[10px] text-gray-600 shrink-0">not saved</span>
        <span
          v-if="!finalOpen && pipeline.finalInstructions.trim()"
          class="text-[10px] text-gray-500"
          title="Section has content"
        >•</span>
      </div>
      <button
        type="button"
        aria-controls="final-instructions"
        :aria-expanded="finalOpen"
        :aria-label="finalOpen ? 'Minimize Final Instructions' : 'Maximize Final Instructions'"
        :title="finalOpen ? 'Minimize Final Instructions' : 'Maximize Final Instructions'"
        class="flex size-5 shrink-0 items-center justify-center rounded text-gray-400 hover:bg-gray-800 hover:text-gray-200 cursor-pointer transition-colors focus-visible:ring-2 focus-visible:ring-blue-500"
        @click="finalOpen = !finalOpen"
      >
        <svg aria-hidden="true" class="size-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path :d="finalOpen ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'" />
        </svg>
      </button>
    </div>
    <textarea
      v-show="finalOpen"
      id="final-instructions"
      v-model="pipeline.finalInstructions"
      placeholder="Optional, this run only (resume calls). Not saved with the session; cleared when you switch sessions. Appended last to the prompt and overrides Additional Instructions on conflict."
      class="min-h-[80px] max-h-[320px] resize-y bg-gray-800/60 border border-dashed border-gray-700 rounded-lg p-3 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:ring-1 focus:ring-blue-500"
    />

    <p v-if="pipeline.error" class="mt-2 text-xs text-red-400">{{ pipeline.error }}</p>
  </div>
</template>
