<script setup lang="ts">
import { computed } from 'vue'
import { usePipelineStore } from '../stores/pipeline'
import { useSessionStore } from '../stores/session'

const pipeline = usePipelineStore()
const session = useSessionStore()

// KNOB-MIRROR moddeg.levels: labels shown in the top-bar dropdown
const moddegOptions = [
  { value: 'low', label: 'Low' },
  { value: 'medium-low', label: 'Med-Low' },
  { value: 'medium', label: 'Medium' },
  { value: 'medium-high', label: 'Med-High' },
  { value: 'high', label: 'High' },
]

const canTailor = computed(
  () =>
    session.hasSession &&
    !session.hasJinjaHazards &&
    !pipeline.isRunning &&
    session.placeholderList.length > 0 &&
    pipeline.jobPosting.trim().length > 0,
)

const disabledReason = computed(() => {
  if (pipeline.isRetrying) return 'A page-limit retry is running — cancel it in the Output panel or wait.'
  if (pipeline.isGeneratingCl) return 'Cover-letter generation is running — cancel it in the Output panel or wait.'
  if (session.hasSession && session.hasJinjaHazards) {
    return (
      'Tailoring is disabled: this document contains template markers ' +
      '({{ }}, {% %}, {# #} or .tex equivalents) that conflict with the ' +
      'internal template engine. Remove them and re-upload.'
    )
  }
  const missing: string[] = []
  if (!session.hasSession) missing.push('upload a resume')
  if (!session.placeholderList.length) missing.push('add at least one placeholder')
  if (!pipeline.jobPosting.trim()) missing.push('paste a job posting')
  if (!missing.length) return ''
  return 'To tailor: ' + missing.join(', and ') + '.'
})

/** Return to the initial no-session view (does not delete saved sessions on disk). */
async function goHome() {
  await pipeline.flushSessionText()
  pipeline.reset()
  session.reset()
}
</script>

<template>
  <header class="flex flex-wrap items-center gap-x-4 gap-y-2 px-5 py-2.5 bg-gray-900 border-b border-gray-800 flex-shrink-0">
    <!-- logo + title: one button, so both go home -->
    <button
      type="button"
      class="flex items-center gap-2 text-lg font-bold tracking-tight text-blue-400 mr-4 select-none cursor-pointer rounded px-0.5 transition-colors hover:text-blue-300 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500/60"
      title="Back to start (clear current session)"
      @click="goHome"
    >
      <!-- KNOB-MIRROR branding: top-bar logo + title (click goes home) -->
      <img src="/Resumate-Logo.png" alt="" class="h-7 w-7 object-contain" draggable="false" />
      <span>Resumate</span>
    </button>

    <!-- model -->
    <label class="flex min-w-0 max-w-full items-center gap-1.5 text-xs text-gray-400">
      Model
      <select
        v-model="pipeline.model"
        class="min-w-0 max-w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-blue-500"
      >
        <option v-for="m in pipeline.models" :key="m.key" :value="m.key">
          {{ m.key }} ({{ m.tier }})
        </option>
      </select>
    </label>

    <!-- retry model: page-fit edits + job-posting declutter -->
    <label
      class="flex min-w-0 max-w-full items-center gap-1.5 text-xs text-gray-400"
      title="Model for the page-fit retries (automatic and manual) and for decluttering the job posting. These calls only trim to fit, so a lighter model usually does fine."
    >
      Retry&nbsp;model
      <select
        v-model="pipeline.retryModel"
        class="min-w-0 max-w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-blue-500"
      >
        <option value="">same as model</option>
        <option v-for="m in pipeline.models" :key="m.key" :value="m.key">
          {{ m.key }} ({{ m.tier }})
        </option>
      </select>
    </label>

    <!-- moddeg -->
    <label class="flex items-center gap-1.5 text-xs text-gray-400">
      Mod&nbsp;Deg
      <select
        v-model="pipeline.moddeg"
        class="bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-blue-500"
      >
        <option v-for="o in moddegOptions" :key="o.value" :value="o.value">{{ o.label }}</option>
      </select>
    </label>

    <!-- faux -->
    <label class="flex items-center gap-1.5 text-xs text-gray-400 cursor-pointer select-none">
      <input
        v-model="pipeline.faux"
        type="checkbox"
        class="accent-blue-500 w-3.5 h-3.5"
      />
      Faux
    </label>

    <!-- quick label -->
    <label class="flex items-center gap-1.5 text-xs text-gray-400 cursor-pointer select-none" title="When on, you can type a custom name right after marking a selection">
      <input
        v-model="pipeline.quickLabel"
        type="checkbox"
        class="accent-blue-500 w-3.5 h-3.5"
      />
      Quick&nbsp;label
    </label>

    <!-- pages -->
    <label class="flex items-center gap-1.5 text-xs text-gray-400">
      Pages
      <input
        :value="pipeline.pages ?? ''"
        type="number"
        min="1"
        placeholder="—"
        class="w-14 bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-blue-500"
        @input="(e) => {
          const v = (e.target as HTMLInputElement).value
          pipeline.pages = v ? parseInt(v) : null
        }"
      />
    </label>

    <!-- spacer -->
    <div class="flex-1 min-w-0" />

    <p
      v-if="pipeline.error"
      class="text-[11px] text-red-400 max-w-md truncate mr-2"
      :title="pipeline.error"
    >
      {{ pipeline.error }}
    </p>

    <div class="relative flex shrink-0 items-stretch gap-2">
      <!-- popup left of the mute button: a cancelled run's LLM reply came back
           and was thrown away. Absolutely positioned so it never shifts the bar. -->
      <Transition name="ignored-pop">
        <button
          v-if="pipeline.ignoredNotice"
          :key="pipeline.ignoredNotice.key"
          type="button"
          role="status"
          :title="pipeline.ignoredNotice.detail"
          class="absolute right-full top-1/2 -translate-y-1/2 mr-2 flex items-center gap-1.5 whitespace-nowrap rounded-md border border-amber-700/50 bg-amber-950/90 px-2.5 py-1 text-[11px] text-amber-200 shadow-lg cursor-pointer hover:bg-amber-900/90"
          @click="pipeline.dismissIgnoredNotice()"
        >
          <svg aria-hidden="true" class="size-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="12" cy="12" r="9" />
            <path d="m5.7 5.7 12.6 12.6" />
          </svg>
          <span>{{ pipeline.ignoredNotice.text }}</span>
        </button>
      </Transition>

      <button
        type="button"
        aria-label="Mute completion sounds"
        :aria-pressed="pipeline.completionSoundsMuted"
        :title="pipeline.completionSoundsMuted ? 'Unmute completion sounds' : 'Mute completion sounds'"
        class="inline-flex w-8 items-center justify-center rounded-lg bg-gray-800 hover:bg-gray-700 cursor-pointer transition-colors focus-visible:ring-2 focus-visible:ring-blue-500"
        :class="pipeline.completionSoundsMuted ? 'text-gray-400' : 'text-gray-200'"
        @click="pipeline.toggleCompletionSounds()"
      >
        <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M11 5 6 9H3v6h3l5 4V5Z" />
          <path v-if="pipeline.completionSoundsMuted" d="m16 9 6 6m0-6-6 6" />
          <path v-else d="M15.5 8.5a5 5 0 0 1 0 7m3-10a9 9 0 0 1 0 13" />
        </svg>
      </button>

      <!-- while tailoring: live stage + elapsed, and the button becomes Cancel -->
      <!-- stage label only where there's room; the Cancel button always fits -->
      <div
        v-if="pipeline.isTailoring && pipeline.activeRun"
        class="hidden xl:flex items-center text-xs text-gray-400 max-w-xs min-w-0"
        :title="pipeline.activeRun.stage"
      >
        <span class="truncate">{{ pipeline.activeRun.stage }}…</span>
      </div>

      <button
        v-if="pipeline.isTailoring"
        type="button"
        :title="`${pipeline.activeRun?.stage ?? 'Running'}… Cancel this run. It works on your placeholders as they were when you clicked Tailor; edits you make now apply to the next run. Credits already spent on the current LLM call are not refunded.`"
        class="flex items-center gap-2 px-4 py-1.5 rounded-lg font-semibold text-sm transition-colors flex-shrink-0 bg-red-600/80 hover:bg-red-500 text-white cursor-pointer"
        @click="pipeline.cancelRun()"
      >
        <svg class="animate-spin h-3.5 w-3.5" viewBox="0 0 24 24" fill="none">
          <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
          <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z" />
        </svg>
        <span>Cancel</span>
        <span class="tabular-nums font-normal text-red-100/80">{{ pipeline.runElapsed }}</span>
      </button>
      <button
        v-else
        :disabled="!canTailor"
        :title="disabledReason || 'Tailor Resume'"
        class="flex items-center gap-2 px-4 py-1.5 rounded-lg font-semibold text-sm transition-colors flex-shrink-0"
        :class="canTailor
          ? 'bg-blue-600 hover:bg-blue-500 text-white cursor-pointer'
          : 'bg-gray-800 text-gray-500 cursor-not-allowed'"
        @click="pipeline.tailor()"
      >
        <span>Tailor Resume</span>
      </button>
    </div>
  </header>
</template>

<style scoped>
/* "cancelled reply ignored" popup: slide in from the mute button */
.ignored-pop-enter-active,
.ignored-pop-leave-active {
  transition: opacity 0.2s ease, transform 0.2s ease;
}
.ignored-pop-enter-from,
.ignored-pop-leave-to {
  opacity: 0;
  /* x only: Tailwind 4's -translate-y-1/2 lives on the separate `translate` property */
  transform: translateX(6px);
}
</style>
