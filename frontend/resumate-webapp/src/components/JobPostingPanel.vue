<script setup lang="ts">
import { usePipelineStore } from '../stores/pipeline'
import SaveIndicator from './SaveIndicator.vue'

const pipeline = usePipelineStore()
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
    <div class="flex items-center gap-2 mt-3 mb-1">
      <label for="additional-context" class="text-xs text-gray-500 uppercase tracking-wider">Additional Context (ACC)</label>
      <SaveIndicator :state="pipeline.accSaveState" />
    </div>
    <textarea
      id="additional-context"
      v-model="pipeline.acc"
      placeholder="Optional extra context for the LLM…"
      @blur="pipeline.flushSessionText()"
      class="min-h-[120px] max-h-[400px] resize-y bg-gray-800/60 border border-gray-700 rounded-lg p-3 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:ring-1 focus:ring-blue-500"
    />

    <!-- additional instructions (saved on the session, like ACC) -->
    <div class="flex items-center gap-2 mt-3 mb-1">
      <label for="additional-instructions" class="text-xs text-gray-500 uppercase tracking-wider">Additional Instructions</label>
      <SaveIndicator :state="pipeline.additionalInstructionsSaveState" />
    </div>
    <textarea
      id="additional-instructions"
      v-model="pipeline.additionalInstructions"
      placeholder="Optional. Saved with this session. Sent with every resume LLM call, including page-fit retries. Cover letters have their own box."
      @blur="pipeline.flushSessionText()"
      class="min-h-[100px] max-h-[320px] resize-y bg-gray-800/60 border border-gray-700 rounded-lg p-3 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:ring-1 focus:ring-blue-500"
    />

    <!-- final instructions (run-only; not saved; appended last to the prompt) -->
    <label class="text-xs text-gray-500 mt-3 mb-1 uppercase tracking-wider flex items-baseline gap-1.5">
      Final Instructions
      <span class="normal-case tracking-normal text-[10px] text-gray-600">not saved</span>
    </label>
    <textarea
      v-model="pipeline.finalInstructions"
      placeholder="Optional, this run only (resume calls). Not saved with the session; cleared when you switch sessions. Appended last to the prompt and overrides Additional Instructions on conflict."
      class="min-h-[80px] max-h-[320px] resize-y bg-gray-800/60 border border-dashed border-gray-700 rounded-lg p-3 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:ring-1 focus:ring-blue-500"
    />

    <p v-if="pipeline.error" class="mt-2 text-xs text-red-400">{{ pipeline.error }}</p>
  </div>
</template>
