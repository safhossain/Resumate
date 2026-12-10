<script setup lang="ts">
import { computed, ref, useTemplateRef, watch } from 'vue'
import { usePipelineStore, type SessionResetMode } from '../stores/pipeline'
import { useSessionStore } from '../stores/session'

const pipeline = usePipelineStore()
const session = useSessionStore()

// KNOB ui.session_reset.remember: lifetime in days of a session's reset confirmation
const RESET_CONFIRM_DAYS = 10
const resetDialog = useTemplateRef<HTMLDialogElement>('resetDialog')
const rememberReset = ref(false)
const pendingReset = ref<{ sessionId: string; mode: SessionResetMode } | null>(null)

function resetCookieName(sessionId: string, mode: SessionResetMode) {
  const prefix = mode === 'defaults' ? 'resumate-reset-confirmed' : 'resumate-session-reset-confirmed'
  return `${prefix}-${encodeURIComponent(sessionId)}`
}

function requestSessionReset(mode: SessionResetMode) {
  const sessionId = session.sessionId
  if (!sessionId) return
  const confirmation = `${resetCookieName(sessionId, mode)}=1`
  if (document.cookie.split(';').some((cookie) => cookie.trim() === confirmation)) {
    void pipeline.resetSessionSettings(mode)
    return
  }
  pendingReset.value = { sessionId, mode }
  rememberReset.value = false
  resetDialog.value?.showModal()
}

function confirmSessionReset() {
  resetDialog.value?.close()
  const reset = pendingReset.value
  if (!reset || reset.sessionId !== session.sessionId) return
  if (rememberReset.value) {
    const maxAge = RESET_CONFIRM_DAYS * 24 * 60 * 60
    document.cookie = `${resetCookieName(reset.sessionId, reset.mode)}=1; Max-Age=${maxAge}; Path=/; SameSite=Strict`
  }
  void pipeline.resetSessionSettings(reset.mode)
}

watch(() => session.sessionId, () => resetDialog.value?.close())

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
    !session.resumeDetachedSensitive.length &&
    !session.parseeBlockReason &&
    !pipeline.isRunning &&
    session.placeholderList.length > 0 &&
    pipeline.jobPosting.trim().length > 0,
)

const showTopBarCancel = computed(
  () => pipeline.isTailoring || (pipeline.isRunning && !pipeline.latestOutput),
)

const disabledReason = computed(() => {
  if (pipeline.isRetrying) return 'A page-limit retry is running — cancel it in the Output panel or wait.'
  if (pipeline.isGeneratingCl) return 'Cover-letter generation is running — cancel it on the Cover Letter tab or wait.'
  if (session.hasSession && session.hasJinjaHazards) {
    return (
      'Tailoring is disabled: this document contains template markers ' +
      '({{ }}, {% %}, {# #} or .tex equivalents) that conflict with the ' +
      'internal template engine. Remove them and re-upload.'
    )
  }
  if (session.resumeDetachedSensitive.length) {
    return (
      'Tailoring is blocked: sensitive placeholder(s) ' +
      session.resumeDetachedSensitive.join(', ') +
      ' lost their place when the file was replaced. Re-attach or discard them ' +
      '(top of the placeholder list) so no personal detail is sent unmarked.'
    )
  }
  if (session.parseeBlockReason) return 'Tailoring is blocked: ' + session.parseeBlockReason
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
  <!-- Controls sit on one vertically centered row with their labels stacked
       above, so the bar keeps one height. It may still wrap on narrow windows. -->
  <header class="flex flex-wrap items-center gap-x-3 gap-y-2 px-5 py-2 bg-gray-900 border-b border-gray-800 flex-shrink-0">
    <!-- logo + title: one button, so both go home -->
    <button
      type="button"
      class="flex items-center gap-2 text-lg font-bold tracking-tight text-blue-400 mr-5 select-none cursor-pointer rounded px-0.5 transition-colors hover:text-blue-300 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500/60"
      title="Back to start (clear current session)"
      @click="goHome"
    >
      <!-- KNOB-MIRROR branding: top-bar logo + title (click goes home) -->
      <img src="/Resumate-Logo.png" alt="" class="h-7 w-7 object-contain" draggable="false" />
      <span>Resumate</span>
    </button>

    <!-- model -->
    <label class="flex min-w-0 max-w-full flex-col gap-0.5">
      <span class="text-[11px] leading-tight text-gray-400">Model</span>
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
      class="flex min-w-0 max-w-full flex-col gap-0.5"
      title="Model for the page-fit retries (automatic and manual) and for decluttering the job posting. These calls only trim to fit, so a lighter model usually does fine."
    >
      <span class="text-[11px] leading-tight text-gray-400">Retry model</span>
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
    <label class="flex flex-col gap-0.5">
      <span class="text-[11px] leading-tight text-gray-400">Mod deg</span>
      <select
        v-model="pipeline.moddeg"
        class="bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-blue-500"
      >
        <option v-for="o in moddegOptions" :key="o.value" :value="o.value">{{ o.label }}</option>
      </select>
    </label>

    <!-- pages -->
    <label class="flex flex-col gap-0.5">
      <span class="text-[11px] leading-tight text-gray-400">Pages</span>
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

    <div class="grid shrink-0 grid-flow-col grid-rows-2 items-center gap-x-3 gap-y-1">
      <label class="flex items-center gap-1.5 text-xs text-gray-400 cursor-pointer select-none">
        <input
          v-model="pipeline.faux"
          type="checkbox"
          class="accent-blue-500 w-3.5 h-3.5"
        />
        Faux
      </label>
      <label class="flex items-center gap-1.5 text-xs text-gray-400 cursor-pointer select-none" title="When on, you can type a custom name right after marking a selection">
        <input
          v-model="pipeline.quickLabel"
          type="checkbox"
          class="accent-blue-500 w-3.5 h-3.5"
        />
        Quick&nbsp;label
      </label>
      <button
        type="button"
        :disabled="!session.hasSession"
        title="Clear Job Posting, Final Instructions, and Cover Letter Instructions. Restore models, Mod Deg, Faux, Quick label, page targets, and Auto-Generate Cover Letter."
        class="flex items-center gap-1.5 rounded text-xs text-gray-400 transition-colors enabled:cursor-pointer enabled:hover:text-gray-200 focus-visible:ring-2 focus-visible:ring-blue-500 disabled:opacity-40"
        @click="requestSessionReset('defaults')"
      >
        <img src="/default-settings.png" alt="" class="size-4 object-contain" draggable="false" />
        Default settings
      </button>
      <button
        type="button"
        :disabled="!session.hasSession"
        title="Close the Output pane. Clear Job Posting, Final Instructions, and Cover Letter Instructions. Restore Mod Deg and Faux."
        class="flex items-center gap-1.5 rounded text-xs text-gray-400 transition-colors enabled:cursor-pointer enabled:hover:text-gray-200 focus-visible:ring-2 focus-visible:ring-blue-500 disabled:opacity-40"
        @click="requestSessionReset('session')"
      >
        <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M3 12a9 9 0 1 1 2.6 6.4M3 5v7h7" />
        </svg>
        Reset session
      </button>
    </div>

    <!-- Right side. basis-0 + grow: it takes whatever width is left, and only
         the mute + run buttons count toward wrapping. Status and error text
         shrink and truncate inside it instead of pushing the button down. -->
    <div class="flex min-w-fit flex-1 basis-0 items-stretch justify-end gap-2">
      <div
        v-if="pipeline.error || showTopBarCancel"
        class="flex w-0 min-w-0 flex-1 flex-col items-end justify-center text-right leading-tight"
      >
        <p
          v-if="pipeline.error"
          class="max-w-full truncate text-[11px] text-red-400"
          :title="pipeline.error"
        >
          {{ pipeline.error }}
        </p>
        <!-- live stage (full text on hover) -->
        <p
          v-if="showTopBarCancel && pipeline.activeRun"
          class="max-w-full truncate text-xs text-gray-400"
          :title="pipeline.activeRun.stage"
        >
          {{ pipeline.activeRun.stage }}…
        </p>
      </div>

      <!-- relative wrapper anchors the "reply ignored" popup to the mute button -->
      <div class="relative flex shrink-0">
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
      </div>

      <!-- Show Cancel here when the run has no control in the Output pane. -->
      <button
        v-if="showTopBarCancel"
        type="button"
        :title="`${pipeline.activeRun?.stage ?? 'Running'}… Cancel this run. Edits you make now apply to the next run. Credits already spent on the current LLM call are not refunded.`"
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

    <dialog
      ref="resetDialog"
      aria-labelledby="reset-session-title"
      aria-describedby="reset-session-description"
      class="fixed inset-0 m-auto w-[calc(100%_-_2rem)] max-w-sm rounded-lg border border-gray-700 bg-gray-900 p-5 text-gray-200 shadow-xl backdrop:bg-black/60"
    >
      <h2 id="reset-session-title" class="text-base font-semibold">
        {{ pendingReset?.mode === 'defaults' ? 'Apply default settings?' : 'Reset this session?' }}
      </h2>
      <p id="reset-session-description" class="mt-2 text-sm text-gray-400">
        This clears the Job Posting, Final Instructions, and saved Cover Letter Instructions.
        <template v-if="pendingReset?.mode === 'defaults'">Model choices and tailoring controls return to their defaults.</template>
        <template v-else>Mod Deg and Faux return to their defaults, and the Output pane closes.</template>
      </p>
      <label class="mt-4 flex cursor-pointer items-start gap-2 text-sm text-gray-300">
        <input v-model="rememberReset" type="checkbox" class="mt-0.5 accent-blue-500" />
        <span>Skip this confirmation for this session for {{ RESET_CONFIRM_DAYS }} days</span>
      </label>
      <div class="mt-5 flex justify-end gap-2">
        <button
          autofocus
          type="button"
          class="cursor-pointer rounded-md px-3 py-1.5 text-sm text-gray-300 hover:bg-gray-800 focus-visible:ring-2 focus-visible:ring-blue-500"
          @click="resetDialog?.close()"
        >Cancel</button>
        <button
          type="button"
          class="cursor-pointer rounded-md bg-blue-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-blue-500 focus-visible:ring-2 focus-visible:ring-blue-500"
          @click="confirmSessionReset"
        >Reset</button>
      </div>
    </dialog>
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
