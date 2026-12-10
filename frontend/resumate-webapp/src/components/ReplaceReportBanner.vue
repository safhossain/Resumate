<script setup lang="ts">
/**
 * Summary of the last "Replace file" on the active document: how many
 * placeholders carried over unchanged, changed inside, moved, or need
 * re-marking, with Undo and Dismiss. Changed and moved placeholders are also
 * marked in the placeholder list until this is dismissed.
 */
import { computed, ref } from 'vue'
import { useSessionStore } from '../stores/session'
import { usePipelineStore } from '../stores/pipeline'
import { showFlash } from '../utils/flash'
import { parseApiError } from '../utils/apiError'

const session = useSessionStore()
const pipeline = usePipelineStore()
const showDetails = ref(false)
const busy = ref(false)

const report = computed(() => session.activeLastReplace)
const changed = computed(() =>
  (report.value?.items ?? []).filter((i) => i.status === 'edited' || i.status === 'relocated'),
)
const docLabel = computed(() =>
  session.viewingCoverLetter ? 'cover letter'
    : session.viewingParsee ? 'ParseeResume'
      : session.isParseeSession ? 'RecruiterResume' : 'resume',
)

function clip(text: string | null, n = 90): string {
  const t = (text ?? '').replace(/\s+/g, ' ').trim()
  return t.length > n ? `${t.slice(0, n - 1)}…` : t
}

async function undo() {
  if (!report.value || busy.value) return
  const ok = window.confirm(
    `Undo the replace? The ${docLabel.value} goes back to the previous file and its placeholders ` +
    'as they were before the replace. Placeholder changes made since are lost.',
  )
  if (!ok) return
  busy.value = true
  try {
    await session.undoReplace(session.activeDoc)
    showFlash('Restored the previous file.', 'info')
  } catch (err) {
    showFlash(`Undo failed: ${parseApiError(err).message}`, 'error')
  } finally {
    busy.value = false
  }
}

async function dismiss() {
  try {
    await session.dismissReplaceReport(session.activeDoc)
  } catch (err) {
    showFlash(`Could not dismiss: ${parseApiError(err).message}`, 'error')
  }
}
</script>

<template>
  <div
    v-if="report"
    class="mx-4 mt-3 rounded-lg border border-sky-800/60 bg-sky-950/40 px-4 py-2.5 text-[11px] leading-relaxed text-sky-100/90"
    role="status"
  >
    <div class="flex items-start gap-2.5">
      <span
        class="mt-0.5 flex h-4 w-4 flex-shrink-0 items-center justify-center rounded-full border border-sky-400/60 font-sans text-[9px] font-semibold text-sky-300"
        aria-hidden="true"
      >↻</span>
      <div class="min-w-0 flex-1">
        <p>
          <b class="text-sky-200">File replaced</b> with
          <span class="break-all text-sky-200">{{ report.original_filename }}</span>
          (version {{ report.revision }}).
          <span class="whitespace-nowrap">{{ report.counts.exact }} unchanged</span>
          <template v-if="report.counts.edited"> · <span class="whitespace-nowrap text-amber-300">{{ report.counts.edited }} changed inside</span></template>
          <template v-if="report.counts.relocated"> · <span class="whitespace-nowrap text-amber-300">{{ report.counts.relocated }} moved</span></template>
          <template v-if="report.counts.detached"> · <span class="whitespace-nowrap text-red-300">{{ report.counts.detached }} need re-marking</span></template>
        </p>
        <p v-if="session.activeDetached.length" class="mt-0.5 text-sky-100/70">
          Placeholders that lost their place are listed at the top of the placeholder list.
          Select their new text here and choose <b class="text-sky-200">Attach to</b>.
        </p>
        <p v-if="report.frozen_outputs" class="mt-0.5 text-sky-100/60">
          {{ report.frozen_outputs }} earlier output{{ report.frozen_outputs === 1 ? '' : 's' }}
          keep{{ report.frozen_outputs === 1 ? 's' : '' }} using the previous file for retries and cover letters.
        </p>
        <p v-if="report.freeze_failed" class="mt-0.5 text-amber-300/90">
          {{ report.freeze_failed }} earlier output{{ report.freeze_failed === 1 ? '' : 's' }} could not
          keep the previous file; retrying {{ report.freeze_failed === 1 ? 'it' : 'them' }} uses the new file.
        </p>

        <button
          v-if="changed.length"
          type="button"
          class="mt-1 cursor-pointer text-sky-300 underline-offset-2 hover:underline"
          :aria-expanded="showDetails"
          @click="showDetails = !showDetails"
        >{{ showDetails ? 'Hide' : 'Show' }} what changed</button>
        <ul v-if="showDetails" class="mt-1 space-y-1">
          <li v-for="item in changed" :key="item.key" class="rounded bg-gray-900/50 px-2 py-1">
            <span class="font-mono text-amber-300">{{ item.key }}</span>
            <span class="ml-1 text-sky-100/50">{{ item.status === 'relocated' ? 'moved' : 'changed inside' }}</span>
            <template v-if="item.status === 'edited'">
              <div class="text-red-300/80 line-through decoration-red-400/40">{{ clip(item.old_text) }}</div>
              <div class="text-emerald-300/90">{{ clip(item.new_text) }}</div>
            </template>
          </li>
        </ul>
      </div>
      <div class="flex flex-shrink-0 items-center gap-1">
        <button
          type="button"
          class="cursor-pointer rounded px-2 py-0.5 text-sky-200 hover:bg-sky-900/60 disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="busy || pipeline.isRunning"
          :title="pipeline.isRunning ? 'Wait for the run to finish' : 'Go back to the previous file'"
          @click="undo"
        >Undo replace</button>
        <button
          type="button"
          class="cursor-pointer rounded px-1.5 py-0.5 text-sky-300/70 hover:bg-sky-900/60 hover:text-sky-200"
          title="Hide this summary"
          aria-label="Dismiss replace summary"
          @click="dismiss"
        >✕</button>
      </div>
    </div>
  </div>
</template>
