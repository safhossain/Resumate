<script setup lang="ts">
import { ref, computed, onUnmounted, watch } from 'vue'
import { usePipelineStore } from '../stores/pipeline'
import { useSessionStore } from '../stores/session'
import type { ChangeLogEntry, StageDownload, StageDiff, FieldDiff } from '../api/client'

const pipeline = usePipelineStore()
const session = useSessionStore()
const activeTab = ref<'output' | 'changes' | 'diff' | 'parsee' | 'cover'>('output')

/* ── resizable panel ──────────────────────────────────────────────── */
// KNOB ui.output_panel.size: Output panel min height, space kept above it, default height
const MIN_HEIGHT = 56  // tall enough to show the header row only
const RESERVED_TOP = 80 // px to leave above the panel for DocumentViewer
const height = ref(288) // default ≈ old max-h-72
const panelEl = ref<HTMLDivElement | null>(null)

let dragStartY = 0
let dragStartHeight = 0

function maxHeight(): number {
  const parent = panelEl.value?.parentElement
  if (!parent) return Infinity
  return Math.max(MIN_HEIGHT, parent.clientHeight - RESERVED_TOP)
}

function onDragMove(e: MouseEvent) {
  const next = dragStartHeight + (dragStartY - e.clientY)
  height.value = Math.min(maxHeight(), Math.max(MIN_HEIGHT, next))
}

function onDragEnd() {
  document.removeEventListener('mousemove', onDragMove)
  document.removeEventListener('mouseup', onDragEnd)
  document.body.style.cursor = ''
  document.body.style.userSelect = ''
}

function startDrag(e: MouseEvent) {
  e.preventDefault()
  dragStartY = e.clientY
  dragStartHeight = height.value
  document.addEventListener('mousemove', onDragMove)
  document.addEventListener('mouseup', onDragEnd)
  document.body.style.cursor = 'ns-resize'
  document.body.style.userSelect = 'none'
}

onUnmounted(onDragEnd)

/** Short badge label derived from the full render_error (full text stays in title + Output body). */
const renderErrorBadge = computed(() => {
  const err = pipeline.latestOutput?.render_error
  if (!err) return ''
  const lower = err.toLowerCase()
  if (lower.includes('unbalanced brace')) return 'Render failed — unbalanced braces'
  if (lower.includes('pdflatex')) return 'Render failed — pdflatex'
  if (lower.includes('pdf was not produced') || lower.includes('expected pdf')) {
    return 'Render failed — no PDF'
  }
  return 'Render failed'
})

/** Stage 1 (initial tailoring) is open by default; all other stages start minimized. */
const collapsed = ref<Record<number, boolean>>({})

const log = computed<ChangeLogEntry[]>(() => pipeline.latestOutput?.changes_log ?? [])

function isOpen(idx: number): boolean {
  // default-open Stage 1 (idx 0); every other stage default-collapsed
  if (idx === 0) {
    return collapsed.value[idx] !== true
  }
  return collapsed.value[idx] === false
}

function toggle(idx: number) {
  collapsed.value = { ...collapsed.value, [idx]: isOpen(idx) }
}

function stageBadgeClass(stage: ChangeLogEntry['stage']): string {
  if (stage === 'initial') return 'bg-blue-900/40 text-blue-300 border-blue-800/60'
  if (stage === 'auto_retry') return 'bg-amber-900/40 text-amber-300 border-amber-800/60'
  return 'bg-purple-900/40 text-purple-300 border-purple-800/60'
}

function downloadBadgeClass(stage: StageDownload['stage']): string {
  if (stage === 'initial') return 'text-blue-400 border-blue-800/50'
  if (stage === 'auto_retry') return 'text-amber-400 border-amber-800/50'
  return 'text-purple-400 border-purple-800/50'
}

const stageDownloads = computed<StageDownload[]>(
  () => pipeline.latestOutput?.stage_downloads ?? [],
)

/** The stage link is the tailored file itself. Tex downloads are PDFs; docx and txt keep their own extension. */
const mainFileExt = computed(() => {
  if (session.fileFormat === 'docx') return '.docx'
  if (session.fileFormat === 'txt') return '.txt'
  return '.pdf'
})

/* ── diff tab ──────────────────────────────────────────────────────── */
const stageDiffs = computed<StageDiff[]>(
  () => pipeline.latestOutput?.stage_diffs ?? [],
)

// Which stage's diff is shown; defaults to the most recent stage.
const selectedStageIdx = ref<number | null>(null)
// What the diff compares against.
const diffBase = ref<'previous' | 'original'>('previous')

// Reset the selection and collapse state whenever a new output arrives.
watch(
  () => pipeline.latestOutput?.output_id,
  () => {
    selectedStageIdx.value = null
    collapsed.value = {}
  },
)

const effectiveStageIdx = computed<number>(() => {
  const n = stageDiffs.value.length
  if (n === 0) return 0
  const sel = selectedStageIdx.value
  if (sel == null || sel < 0 || sel >= n) return n - 1
  return sel
})

const currentStageDiff = computed<StageDiff | null>(
  () => stageDiffs.value[effectiveStageIdx.value] ?? null,
)

const currentDiffList = computed<FieldDiff[]>(() => {
  const sd = currentStageDiff.value
  if (!sd) return []
  return diffBase.value === 'original' ? sd.vs_original : sd.vs_previous
})

// For stage 1 the "previous" IS the original, so the toggle is redundant there.
const previousIsOriginal = computed<boolean>(
  () => currentStageDiff.value?.previous_label === 'Original',
)

function diffStageBadgeClass(stage: StageDiff['stage']): string {
  if (stage === 'initial') return 'bg-blue-900/40 text-blue-300 border-blue-800/60'
  if (stage === 'auto_retry') return 'bg-amber-900/40 text-amber-300 border-amber-800/60'
  return 'bg-purple-900/40 text-purple-300 border-purple-800/60'
}

function valueLines(value: string): string[] {
  if (value === '') return []
  return value.split('\n')
}

/* ── what the LLM saw / found (Changes tab) ──────────────────────────── */
const showPosting = ref(false)
const keywords = computed<string[]>(() => pipeline.latestOutput?.keywords ?? [])
const missingKeywords = computed(() => new Set(pipeline.latestOutput?.keywords_missing ?? []))

const DECLUTTER_LABEL: Record<string, string> = {
  decluttered: 'pay, benefits and legal boilerplate removed',
  cached: 'decluttered earlier for this posting, reused',
  skipped: 'short posting, sent as is',
  rejected: 'declutter result looked truncated, raw posting sent',
}
const declutterLabel = computed(() => {
  const st = pipeline.latestOutput?.declutter_status ?? ''
  if (st.startsWith('failed')) return 'declutter call failed, raw posting sent'
  return DECLUTTER_LABEL[st] ?? st
})

/* ── cover letter ──────────────────────────────────────────────────── */
const clView = ref<'output' | 'changes' | 'diff'>('output')

const clOutput = computed(() => pipeline.latestClOutput)

/** Stale = a newer resume output exists than the one the letter was based on. */
const clStale = computed(() => {
  if (session.coverLetter?.stale) return true
  const cl = clOutput.value
  if (!cl) return false
  return cl.stale || cl.based_on_output_id !== pipeline.latestOutput?.output_id
})

const canGenerateCl = computed(() => {
  if (!pipeline.latestOutput || pipeline.latestOutput.render_error) return false
  if (pipeline.isTailoring || pipeline.isRetrying || pipeline.isGeneratingCl) return false
  if (session.clHasJinjaHazards) return false
  if (detachedSensitive.value.length) return false
  return true
})

/** Sensitive placeholders a file replace left detached (resume or letter):
 * their values scrub the ACC, so the letter waits until they are resolved. */
const detachedSensitive = computed(() => [
  ...session.resumeDetachedSensitive,
  ...session.clDetachedSensitive,
])

const clButtonLabel = computed(() => {
  if (pipeline.isGeneratingCl) {
    return `Cancel cover letter (${pipeline.activeRun?.stage ?? 'running'}… ${pipeline.runElapsed})`
  }
  if (clOutput.value && clStale.value) return 'Regenerate Cover Letter (stale)'
  if (clOutput.value) return 'Regenerate Cover Letter'
  return 'Generate Cover Letter'
})

async function onClButton() {
  // Keep Cancel reachable: the button lives inside the Cover Letter pane.
  activeTab.value = 'cover'
  if (pipeline.isGeneratingCl) {
    await pipeline.cancelRun()
    return
  }
  const before = pipeline.latestClOutput
  await pipeline.generateCoverLetter()
  // Only jump to the letter when this run produced one (not on cancel).
  if (pipeline.latestClOutput && pipeline.latestClOutput !== before && !pipeline.clError) {
    activeTab.value = 'cover'
    clView.value = 'output'
  }
}

// Auto-generate (and re-attach) also land on the Cover Letter pane so Cancel
// stays next to the Output subtab rather than in the panel header.
watch(
  () => pipeline.isGeneratingCl,
  (running) => {
    if (running) activeTab.value = 'cover'
  },
)

const clDiff = computed<StageDiff | null>(() => {
  const diffs = clOutput.value?.stage_diffs ?? []
  return diffs.length ? diffs[diffs.length - 1] : null
})

/* ── ParseeResume (Parsee sessions) ────────────────────────────────── */
const parseeOut = computed(() => pipeline.latestOutput?.parsee ?? null)
const showParseeTab = computed(() => session.isParseeSession && !!parseeOut.value)

// An output from a session switched to/from Parsee must not keep the tab.
watch(showParseeTab, (shown) => {
  if (!shown && activeTab.value === 'parsee') activeTab.value = 'output'
})

const parseeButtonLabel = computed(() => {
  if (pipeline.isRegeneratingParsee) {
    return `Cancel (${pipeline.activeRun?.stage ?? 'running'}… ${pipeline.runElapsed})`
  }
  return 'Regenerate ParseeResume'
})

async function onParseeButton() {
  if (pipeline.isRegeneratingParsee) {
    await pipeline.cancelRun()
    return
  }
  await pipeline.regenerateParsee()
}

// Manual resume retry is blocked while another run is in flight; while the
// retry itself runs, the button cancels it.
const retryBlocked = computed(() => pipeline.isRunning && !pipeline.isRetrying)

function onRetryButton() {
  if (pipeline.isRetrying) void pipeline.cancelRun()
  else void pipeline.retry()
}
</script>

<template>
  <div
    v-if="pipeline.latestOutput"
    ref="panelEl"
    class="relative border-t border-gray-800 bg-[#0d111c] flex-shrink-0 flex flex-col"
    :style="{ height: height + 'px' }"
  >
    <!-- drag handle (sibling of the scroll container, so it never scrolls away) -->
    <div
      class="absolute top-0 left-0 right-0 h-2.5 -translate-y-1/2 z-20 cursor-ns-resize group"
      title="Drag to resize"
      @mousedown="startDrag"
    >
      <div class="h-full w-full group-hover:bg-blue-500/40 transition-colors" />
    </div>

    <!-- scrollable content wrapper -->
    <div class="flex-1 min-h-0 overflow-y-auto">
    <!-- sticky header ------------------------------------------------ -->
    <!-- wraps as whole groups when narrow; no label breaks mid-phrase -->
    <div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 px-5 py-2 border-b border-gray-800 bg-[#0d111c] sticky top-0 z-10">
      <div class="flex flex-wrap items-center gap-x-3 gap-y-1.5 whitespace-nowrap">

        <!-- tabs -->
        <div class="flex flex-wrap gap-1">
          <button
            class="text-xs font-semibold uppercase tracking-wider px-2.5 py-0.5 rounded transition-colors"
            :class="activeTab === 'output'
              ? 'bg-gray-700 text-gray-200'
              : 'text-gray-500 hover:text-gray-300'"
            @click="activeTab = 'output'"
          >
            Output
          </button>
          <button
            class="text-xs font-semibold uppercase tracking-wider px-2.5 py-0.5 rounded transition-colors"
            :class="activeTab === 'changes'
              ? 'bg-gray-700 text-gray-200'
              : 'text-gray-500 hover:text-gray-300'"
            @click="activeTab = 'changes'"
          >
            Changes Made
          </button>
          <button
            v-if="stageDiffs.length"
            class="text-xs font-semibold uppercase tracking-wider px-2.5 py-0.5 rounded transition-colors"
            :class="activeTab === 'diff'
              ? 'bg-gray-700 text-gray-200'
              : 'text-gray-500 hover:text-gray-300'"
            @click="activeTab = 'diff'"
          >
            Diff
          </button>
          <button
            v-if="showParseeTab"
            class="text-xs font-semibold uppercase tracking-wider px-2.5 py-0.5 rounded transition-colors flex items-center gap-1"
            :class="activeTab === 'parsee'
              ? 'bg-violet-800/60 text-violet-200'
              : 'text-violet-500 hover:text-violet-300'"
            @click="activeTab = 'parsee'"
          >
            ParseeResume
            <span
              v-if="parseeOut?.status === 'failed'"
              class="px-1 py-0 rounded bg-red-900/50 text-red-300 text-[9px] font-semibold normal-case"
              title="The ParseeResume could not be made for this output; open the tab to regenerate it"
            >failed</span>
          </button>
          <button
            class="text-xs font-semibold uppercase tracking-wider px-2.5 py-0.5 rounded transition-colors flex items-center gap-1"
            :class="activeTab === 'cover'
              ? 'bg-teal-800/60 text-teal-200'
              : 'text-teal-600 hover:text-teal-300'"
            @click="activeTab = 'cover'"
          >
            Cover Letter
            <span
              v-if="clOutput && clStale"
              class="px-1 py-0 rounded bg-amber-900/50 text-amber-300 text-[9px] font-semibold normal-case"
              title="A newer resume output exists — regenerate the cover letter"
            >stale</span>
          </button>
        </div>

        <!-- render error badge — short label; full cause is in title + Output preview -->
        <span
          v-if="pipeline.latestOutput.render_error"
          class="text-xs px-2 py-0.5 rounded-full bg-red-900/40 text-red-400 max-w-xs truncate"
          :title="pipeline.latestOutput.render_error"
        >
          {{ renderErrorBadge }}
        </span>

        <!-- cover-letter error badge (CL failures never break the resume pipeline) -->
        <span
          v-if="pipeline.clError"
          class="text-xs px-2 py-0.5 rounded-full bg-red-900/40 text-red-400 max-w-xs truncate"
          :title="pipeline.clError"
        >
          Cover letter failed
        </span>

        <!-- page info badge + retry count, kept together -->
        <span class="flex items-center gap-2">
          <span
            v-if="pipeline.latestOutput.page_info"
            class="text-xs px-2 py-0.5 rounded-full"
            :class="pipeline.latestOutput.page_info.within_target
              ? 'bg-green-900/40 text-green-400'
              : 'bg-red-900/40 text-red-400'"
          >
            {{ pipeline.latestOutput.page_info.page_count }} page(s)
            <template v-if="pipeline.latestOutput.page_info.target_pages">
              / target {{ pipeline.latestOutput.page_info.target_pages }}
            </template>
          </span>

          <span
            v-if="pipeline.latestOutput.retry_number"
            class="text-[10px] text-gray-500"
          >
            retry #{{ pipeline.latestOutput.retry_number }}
          </span>
        </span>
      </div>

      <div class="ml-auto flex flex-wrap items-center justify-end gap-2 whitespace-nowrap">
        <!-- retry -->
        <button
          v-if="pipeline.latestOutput.can_retry"
          :disabled="retryBlocked"
          :title="pipeline.isRetrying
            ? 'Cancel this retry (credits already spent are not refunded)'
            : retryBlocked
              ? 'Blocked while another run is in progress'
              : 'Retry resume tailoring against the page limit'"
          class="px-3 py-1 rounded text-xs font-medium transition-colors disabled:opacity-50"
          :class="pipeline.isRetrying
            ? 'bg-red-600/30 text-red-300 hover:bg-red-600/50'
            : 'bg-amber-600/20 text-amber-400 hover:bg-amber-600/40'"
          @click="onRetryButton"
        >
          <span v-if="pipeline.isRetrying">
            Cancel retry ({{ pipeline.activeRun?.stage }}… {{ pipeline.runElapsed }})
          </span>
          <span v-else>Retry (page limit)</span>
        </button>

        <!-- per-stage downloads -->
        <template v-if="stageDownloads.length">
          <div
            v-for="sd in stageDownloads"
            :key="sd.stage"
            class="flex items-center gap-1 border rounded px-1.5 py-0.5"
            :class="downloadBadgeClass(sd.stage)"
          >
            <span class="text-[10px] font-semibold uppercase tracking-wide select-none mr-0.5">{{ sd.label }}</span>
            <a
              v-if="sd.pdf_url"
              :href="sd.pdf_url"
              download
              class="text-[11px] font-medium px-1.5 py-0.5 rounded hover:bg-white/10 transition-colors"
              :title="`Download ${mainFileExt}`"
            >{{ mainFileExt }}</a>
            <a
              v-if="sd.tex_url"
              :href="sd.tex_url"
              download
              class="text-[11px] font-medium px-1.5 py-0.5 rounded hover:bg-white/10 transition-colors"
              title="Download LaTeX source"
            >.tex</a>
          </div>
        </template>

        <!-- fallback download (older outputs without stage_downloads) -->
        <a
          v-else
          :href="pipeline.latestOutput.download_url"
          download
          class="px-3 py-1 rounded text-xs font-medium bg-blue-600/20 text-blue-400 hover:bg-blue-600/40 transition-colors"
        >
          Download
        </a>
      </div>
    </div>

    <!-- tab content -------------------------------------------------- -->

    <!-- Output -->
    <div
      v-if="activeTab === 'output'"
      class="p-5 prose prose-invert prose-sm max-w-none"
      v-html="pipeline.latestOutput.preview_html"
    />

    <!-- ParseeResume -->
    <div v-else-if="activeTab === 'parsee' && parseeOut" class="p-5 space-y-3">
      <div class="flex flex-wrap items-center gap-2">
        <button
          class="px-3 py-1 rounded text-xs font-medium transition-colors disabled:opacity-50"
          :class="pipeline.isRegeneratingParsee
            ? 'bg-red-600/30 text-red-300 hover:bg-red-600/50'
            : parseeOut.status === 'failed'
              ? 'bg-violet-600/40 text-violet-100 hover:bg-violet-600/60'
              : 'bg-violet-600/20 text-violet-300 hover:bg-violet-600/40'"
          :disabled="pipeline.isRunning && !pipeline.isRegeneratingParsee"
          :title="pipeline.isRegeneratingParsee
            ? 'Cancel (credits already spent are not refunded)'
            : pipeline.isRunning
              ? 'Blocked while another run is in progress'
              : 'Remake the ParseeResume of this output from the same first-pass RecruiterResume values'"
          @click="onParseeButton"
        >{{ parseeButtonLabel }}</button>
        <a
          v-if="parseeOut.download_url"
          :href="parseeOut.download_url"
          download
          class="px-3 py-1 rounded text-xs font-medium bg-violet-600/20 text-violet-300 hover:bg-violet-600/40 transition-colors"
        >Download .docx</a>
        <span v-if="parseeOut.model" class="text-[10px] text-gray-500">written by {{ parseeOut.model }}</span>
      </div>

      <div
        v-if="parseeOut.status === 'failed'"
        class="rounded border border-red-800/70 bg-red-950/50 p-3 text-xs text-red-200 whitespace-pre-wrap"
      >
        <p class="mb-1 font-semibold text-red-300">ParseeResume failed</p>
        {{ parseeOut.error || 'Unknown error.' }}
        <p class="mt-1 text-red-300/80">The RecruiterResume is unaffected. Regenerate to try again.</p>
      </div>

      <p v-if="parseeOut.summary" class="text-xs text-gray-300 leading-relaxed">{{ parseeOut.summary }}</p>

      <div class="text-[11px] text-gray-400 space-y-1">
        <p>
          <span class="font-semibold text-teal-300">Mirrored</span>
          ({{ parseeOut.mirrored_keys.length }}, first-pass RecruiterResume values):
          <span class="font-mono text-gray-500">{{ parseeOut.mirrored_keys.join(', ') || 'none' }}</span>
        </p>
        <p>
          <span class="font-semibold text-violet-300">Written for the ParseeResume</span>
          ({{ parseeOut.written_keys.length }}):
          <span class="font-mono text-gray-500">{{ parseeOut.written_keys.join(', ') || 'none' }}</span>
        </p>
        <p v-if="parseeOut.removed_keys?.length">
          <span class="font-semibold text-red-300">Removed for this posting</span>
          ({{ parseeOut.removed_keys.length }}):
          <span class="font-mono text-gray-500">{{ parseeOut.removed_keys.join(', ') }}</span>
        </p>
      </div>

      <div v-if="parseeOut.diffs.length" class="space-y-2">
        <div
          v-for="d in parseeOut.diffs"
          :key="d.key"
          class="rounded border border-gray-800 bg-gray-950/60 text-[11px] font-mono"
        >
          <p class="px-2 py-1 border-b border-gray-800 text-violet-300">
            {{ d.key }}
            <span
              v-if="d.change_type === 'removed'"
              class="ml-1 rounded bg-red-900/50 px-1 text-[9px] font-semibold text-red-300 font-sans"
            >removed</span>
          </p>
          <p
            v-for="(line, i) in valueLines(d.old)"
            :key="'o' + i"
            class="px-2 bg-red-950/40 text-red-300 whitespace-pre-wrap"
          >- {{ line }}</p>
          <p
            v-for="(line, i) in valueLines(d.new)"
            :key="'n' + i"
            class="px-2 bg-green-950/40 text-green-300 whitespace-pre-wrap"
          >+ {{ line }}</p>
        </div>
      </div>

      <div
        v-if="parseeOut.preview_html"
        class="prose prose-invert prose-sm max-w-none border-t border-gray-800 pt-3"
        v-html="parseeOut.preview_html"
      />
    </div>

    <!-- Cover Letter -->
    <div v-else-if="activeTab === 'cover' && clOutput" class="p-5 space-y-3">
      <!-- voice guide: recommend a personal one when the generic default is in use -->
      <details
        v-if="pipeline.voiceGuide && !pipeline.voiceGuide.custom"
        open
        class="rounded-lg border border-amber-800/50 bg-amber-950/30 px-3 py-2 text-[11px] text-amber-100/90 leading-relaxed"
      >
        <summary class="cursor-pointer font-semibold text-amber-200">
          Recommended: create your own cover-letter voice guide
        </summary>
        <p class="mt-1">
          Letters now use a generic voice. A guide written from your own edits makes them
          sound like you. To make one:
        </p>
        <ol class="list-decimal ml-4 mt-1 space-y-0.5">
          <li>Generate letters for a while, and rewrite each one the way you would actually send it. Keep your sent versions.</li>
          <li>
            Ask an AI coding agent (e.g. Claude Code) to compare the generated drafts (they are in
            <code class="text-amber-200">backend/sessions/</code>) with your sent letters and write a Markdown
            voice guide: how you open and close, your tone, what you always cut, how you handle gaps,
            plus one or two example letters.
          </li>
          <li>
            Save it as <code class="text-amber-200">{{ pipeline.voiceGuide.path }}</code>. That folder is
            gitignored, and the file is read on every cover-letter call, so no restart is needed.
          </li>
        </ol>
      </details>

      <!-- what this letter used, and what the local checks did -->
      <div class="flex items-center gap-2 flex-wrap text-[10px] text-gray-500">
        <span v-if="clOutput.model">
          model {{ clOutput.model }}<template v-if="clOutput.retry_count && clOutput.retry_model"> · retries {{ clOutput.retry_model }}</template>
        </span>
        <span
          v-if="clOutput.voice_guide"
          class="px-1.5 py-0.5 rounded"
          :class="clOutput.voice_guide === 'custom' ? 'bg-teal-900/40 text-teal-300' : 'bg-gray-800 text-gray-400'"
        >{{ clOutput.voice_guide === 'custom' ? 'your voice guide' : 'generic voice' }}</span>
      </div>
      <ul v-if="clOutput.checks?.length" class="space-y-0.5">
        <li v-for="(c, i) in clOutput.checks" :key="i" class="text-[11px] text-amber-300/90">{{ c }}</li>
      </ul>

      <!-- header row: badges + download + subtabs -->
      <div class="flex items-center gap-2 flex-wrap whitespace-nowrap">
        <span class="px-1.5 py-0.5 rounded bg-teal-900/40 text-teal-300 text-[10px] font-semibold uppercase">
          {{ clOutput.mode === 'freeform' ? 'generated .txt' : clOutput.file_format }}
        </span>
        <span
          v-if="clOutput.page_info"
          class="text-xs px-2 py-0.5 rounded-full"
          :class="clOutput.page_info.within_target
            ? 'bg-green-900/40 text-green-400'
            : 'bg-red-900/40 text-red-400'"
        >
          {{ clOutput.page_info.page_count }} page(s)
          <template v-if="clOutput.page_info.target_pages">
            / target {{ clOutput.page_info.target_pages }}
          </template>
        </span>
        <span v-if="clOutput.retry_count" class="text-[10px] text-gray-500">
          {{ clOutput.retry_count }} auto page-retr{{ clOutput.retry_count === 1 ? 'y' : 'ies' }}
        </span>
        <span
          v-if="clStale"
          class="text-[10px] px-1.5 py-0.5 rounded bg-amber-900/50 text-amber-300"
          title="A newer resume output exists — regenerate the cover letter"
        >stale — based on an older resume output</span>

        <div class="flex-1" />

        <!-- regenerate / cancel, then Output · Changes · Diff -->
        <button
          :disabled="!canGenerateCl && !pipeline.isGeneratingCl"
          :title="pipeline.isGeneratingCl
            ? 'Cancel cover-letter generation (credits already spent are not refunded)'
            : session.clHasJinjaHazards
            ? 'The uploaded cover letter contains template markers — remove them and re-upload'
            : detachedSensitive.length
            ? `Blocked: sensitive placeholder(s) ${detachedSensitive.join(', ')} lost their place in a replaced file. Re-attach or discard them first.`
            : clStale
              ? 'The resume changed since the last cover letter — generate a fresh one'
              : 'Generate a cover letter based on this tailored resume'"
          class="px-3 py-1 rounded text-xs font-medium transition-colors disabled:opacity-50 flex items-center gap-1.5"
          :class="pipeline.isGeneratingCl
            ? 'bg-red-600/30 text-red-300 hover:bg-red-600/50'
            : clStale
              ? 'bg-amber-600/20 text-amber-300 hover:bg-amber-600/40'
              : 'bg-teal-600/20 text-teal-300 hover:bg-teal-600/40'"
          @click="onClButton"
        >
          <svg v-if="pipeline.isGeneratingCl" class="animate-spin h-3 w-3" viewBox="0 0 24 24" fill="none">
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z" />
          </svg>
          {{ clButtonLabel }}
        </button>

        <div class="flex gap-1">
          <button
            v-for="v in (['output', 'changes', 'diff'] as const)"
            :key="v"
            v-show="v !== 'diff' || clDiff"
            class="text-[11px] font-medium px-2 py-0.5 rounded capitalize transition-colors"
            :class="clView === v ? 'bg-gray-700 text-gray-200' : 'text-gray-500 hover:text-gray-300'"
            @click="clView = v"
          >{{ v }}</button>
        </div>

        <a
          :href="clOutput.download_url"
          download
          class="px-3 py-1 rounded text-xs font-medium bg-teal-600/20 text-teal-300 hover:bg-teal-600/40 transition-colors"
        >
          Download
        </a>
      </div>

      <!-- table actions log (template mode, docx) -->
      <div
        v-if="clOutput.table_actions.length && clView === 'output'"
        class="rounded-lg border border-gray-800 bg-gray-900/60 px-3 py-2"
      >
        <p class="text-[10px] uppercase tracking-wider text-gray-500 mb-1.5">Table actions</p>
        <ul class="space-y-1">
          <li
            v-for="(ta, i) in clOutput.table_actions"
            :key="i"
            class="flex items-start gap-2 text-[11px] font-mono"
          >
            <span
              class="px-1.5 py-0 rounded text-[9px] font-semibold uppercase flex-shrink-0 mt-0.5"
              :class="ta.status === 'applied'
                ? 'bg-green-900/40 text-green-300'
                : 'bg-red-900/40 text-red-300'"
            >{{ ta.status }}</span>
            <span class="text-gray-300 break-all">{{ ta.description }}</span>
            <span v-if="ta.reason" class="text-red-400/80 break-words">— {{ ta.reason }}</span>
          </li>
        </ul>
      </div>

      <!-- output preview -->
      <div
        v-if="clView === 'output'"
        class="prose prose-invert prose-sm max-w-none"
        v-html="clOutput.preview_html"
      />

      <!-- changes log -->
      <div v-else-if="clView === 'changes'" class="space-y-2">
        <div
          v-for="(entry, idx) in clOutput.changes_log"
          :key="idx"
          class="rounded-lg border border-gray-800 bg-gray-900/60"
        >
          <div class="flex items-center gap-2 px-3 py-2">
            <span
              class="text-[10px] font-semibold uppercase tracking-wider px-1.5 py-0.5 rounded border"
              :class="entry.stage === 'initial'
                ? 'bg-teal-900/40 text-teal-300 border-teal-800/60'
                : 'bg-amber-900/40 text-amber-300 border-amber-800/60'"
            >Stage {{ idx + 1 }}</span>
            <span class="text-sm text-gray-300 flex-1 truncate">{{ entry.label }}</span>
            <span
              v-if="entry.page_count != null && entry.target_pages != null"
              class="text-[10px] text-gray-500"
            >{{ entry.page_count }}p / target {{ entry.target_pages }}p</span>
          </div>
          <div class="px-4 pb-3 pt-1 border-t border-gray-800/60 space-y-2">
            <div
              v-if="entry.summary"
              class="rounded border border-teal-900/60 bg-teal-950/30 px-3 py-2"
            >
              <p class="text-[10px] uppercase tracking-wider text-teal-500 mb-0.5">Summary</p>
              <p class="text-sm text-teal-100/90 leading-relaxed">{{ entry.summary }}</p>
            </div>
            <p
              v-if="entry.text"
              class="text-sm text-gray-300 leading-relaxed whitespace-pre-wrap"
            >{{ entry.text }}</p>
            <p v-else-if="!entry.summary" class="text-xs text-gray-600 italic">(empty summary returned for this stage)</p>
          </div>
        </div>
        <p v-if="!clOutput.changes_log.length" class="text-sm text-gray-500 italic">
          No changes summary returned.
        </p>
      </div>

      <!-- diff (placeholder hunks of the final stage vs the uploaded original) -->
      <div v-else-if="clView === 'diff'" class="space-y-3">
        <template v-if="clDiff && clDiff.vs_original.length">
          <p class="text-[11px] text-gray-500">
            Comparing <span class="text-gray-300">{{ clDiff.label }}</span>
            against <span class="text-gray-300">the uploaded cover letter</span>
          </p>
          <div
            v-for="fd in clDiff.vs_original"
            :key="fd.key"
            class="rounded-lg border border-gray-800 bg-gray-900/60 overflow-hidden"
          >
            <div class="flex items-center gap-2 px-3 py-1.5 border-b border-gray-800/60 bg-gray-900/40">
              <span class="text-[11px] font-mono text-gray-300">{{ fd.key }}</span>
              <span
                class="text-[10px] font-semibold uppercase tracking-wider px-1.5 py-0.5 rounded"
                :class="fd.change_type === 'added'
                  ? 'bg-green-900/40 text-green-300'
                  : fd.change_type === 'removed'
                    ? 'bg-red-900/40 text-red-300'
                    : 'bg-gray-700/60 text-gray-300'"
              >{{ fd.change_type }}</span>
            </div>
            <div class="font-mono text-[12px] leading-relaxed">
              <div
                v-for="(line, li) in valueLines(fd.old)"
                :key="'o' + li"
                class="flex gap-2 px-3 py-0.5 bg-red-950/30 text-red-300 whitespace-pre-wrap break-words"
              >
                <span class="select-none text-red-500/70">-</span>
                <span class="flex-1">{{ line || ' ' }}</span>
              </div>
              <div
                v-for="(line, li) in valueLines(fd.new)"
                :key="'n' + li"
                class="flex gap-2 px-3 py-0.5 bg-green-950/30 text-green-300 whitespace-pre-wrap break-words"
              >
                <span class="select-none text-green-500/70">+</span>
                <span class="flex-1">{{ line || ' ' }}</span>
              </div>
            </div>
          </div>
        </template>
        <p v-else class="text-sm text-gray-500 italic">
          No placeholder changes to diff
          {{ clOutput.mode === 'freeform' ? '(letter generated from scratch — see Output)' : '' }}.
        </p>
      </div>
    </div>

    <!-- Cover Letter tab before any letter exists -->
    <div v-else-if="activeTab === 'cover'" class="p-5 space-y-3">
      <!-- voice guide: recommend a personal one when the generic default is in use -->
      <details
        v-if="pipeline.voiceGuide && !pipeline.voiceGuide.custom"
        open
        class="rounded-lg border border-amber-800/50 bg-amber-950/30 px-3 py-2 text-[11px] text-amber-100/90 leading-relaxed"
      >
        <summary class="cursor-pointer font-semibold text-amber-200">
          Recommended: create your own cover-letter voice guide
        </summary>
        <p class="mt-1">
          Letters now use a generic voice. A guide written from your own edits makes them
          sound like you. To make one:
        </p>
        <ol class="list-decimal ml-4 mt-1 space-y-0.5">
          <li>Generate letters for a while, and rewrite each one the way you would actually send it. Keep your sent versions.</li>
          <li>
            Ask an AI coding agent (e.g. Claude Code) to compare the generated drafts (they are in
            <code class="text-amber-200">backend/sessions/</code>) with your sent letters and write a Markdown
            voice guide: how you open and close, your tone, what you always cut, how you handle gaps,
            plus one or two example letters.
          </li>
          <li>
            Save it as <code class="text-amber-200">{{ pipeline.voiceGuide.path }}</code>. That folder is
            gitignored, and the file is read on every cover-letter call, so no restart is needed.
          </li>
        </ol>
      </details>

      <div class="flex items-center gap-2 flex-wrap">
        <button
          :disabled="!canGenerateCl && !pipeline.isGeneratingCl"
          :title="pipeline.isGeneratingCl
            ? 'Cancel cover-letter generation (credits already spent are not refunded)'
            : session.clHasJinjaHazards
            ? 'The uploaded cover letter contains template markers — remove them and re-upload'
            : detachedSensitive.length
            ? `Blocked: sensitive placeholder(s) ${detachedSensitive.join(', ')} lost their place in a replaced file. Re-attach or discard them first.`
            : 'Generate a cover letter based on this tailored resume'"
          class="px-3 py-1 rounded text-xs font-medium transition-colors disabled:opacity-50 flex items-center gap-1.5"
          :class="pipeline.isGeneratingCl
            ? 'bg-red-600/30 text-red-300 hover:bg-red-600/50'
            : 'bg-teal-600/20 text-teal-300 hover:bg-teal-600/40'"
          @click="onClButton"
        >
          <svg v-if="pipeline.isGeneratingCl" class="animate-spin h-3 w-3" viewBox="0 0 24 24" fill="none">
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z" />
          </svg>
          {{ clButtonLabel }}
        </button>
      </div>

      <p class="text-sm text-gray-500 italic">No cover letter yet for this output.</p>
    </div>

    <!-- Diff -->
    <div v-else-if="activeTab === 'diff'" class="p-5 space-y-3">
      <!-- controls: stage selector + comparison-base toggle -->
      <div class="flex items-center justify-between gap-3 flex-wrap">
        <!-- stage selector -->
        <div class="flex items-center gap-1 flex-wrap">
          <span class="text-[10px] uppercase tracking-wider text-gray-500 mr-1">Stage</span>
          <button
            v-for="(sd, idx) in stageDiffs"
            :key="idx"
            class="text-[11px] font-medium px-2 py-0.5 rounded border transition-colors"
            :class="idx === effectiveStageIdx
              ? diffStageBadgeClass(sd.stage)
              : 'border-gray-800 text-gray-500 hover:text-gray-300'"
            :title="sd.label"
            @click="selectedStageIdx = idx"
          >
            {{ sd.stage_index }}. {{ sd.label }}
          </button>
        </div>

        <!-- comparison-base toggle -->
        <div class="flex items-center gap-1">
          <button
            class="text-[11px] font-medium px-2 py-0.5 rounded transition-colors"
            :class="diffBase === 'previous'
              ? 'bg-gray-700 text-gray-200'
              : 'text-gray-500 hover:text-gray-300'"
            :title="currentStageDiff ? `vs ${currentStageDiff.previous_label}` : 'vs previous stage'"
            @click="diffBase = 'previous'"
          >
            vs Previous
          </button>
          <button
            class="text-[11px] font-medium px-2 py-0.5 rounded transition-colors"
            :class="diffBase === 'original'
              ? 'bg-gray-700 text-gray-200'
              : 'text-gray-500 hover:text-gray-300'"
            @click="diffBase = 'original'"
          >
            vs Original
          </button>
        </div>
      </div>

      <!-- context line explaining the active comparison -->
      <p class="text-[11px] text-gray-500">
        <template v-if="diffBase === 'previous'">
          Comparing <span class="text-gray-300">{{ currentStageDiff?.label }}</span>
          against <span class="text-gray-300">{{ currentStageDiff?.previous_label }}</span>
          <span v-if="previousIsOriginal" class="text-gray-600"> (this stage's previous is the original)</span>
        </template>
        <template v-else>
          Comparing <span class="text-gray-300">{{ currentStageDiff?.label }}</span>
          against <span class="text-gray-300">the original</span>
        </template>
      </p>

      <!-- per-placeholder hunks -->
      <template v-if="currentDiffList.length">
        <div
          v-for="fd in currentDiffList"
          :key="fd.key"
          class="rounded-lg border border-gray-800 bg-gray-900/60 overflow-hidden"
        >
          <div class="flex items-center gap-2 px-3 py-1.5 border-b border-gray-800/60 bg-gray-900/40">
            <span class="text-[11px] font-mono text-gray-300">{{ fd.key }}</span>
            <span
              class="text-[10px] font-semibold uppercase tracking-wider px-1.5 py-0.5 rounded"
              :class="fd.change_type === 'added'
                ? 'bg-green-900/40 text-green-300'
                : fd.change_type === 'removed'
                  ? 'bg-red-900/40 text-red-300'
                  : 'bg-gray-700/60 text-gray-300'"
            >{{ fd.change_type }}</span>
          </div>
          <div class="font-mono text-[12px] leading-relaxed">
            <div
              v-for="(line, li) in valueLines(fd.old)"
              :key="'o' + li"
              class="flex gap-2 px-3 py-0.5 bg-red-950/30 text-red-300 whitespace-pre-wrap break-words"
            >
              <span class="select-none text-red-500/70">-</span>
              <span class="flex-1">{{ line || ' ' }}</span>
            </div>
            <div
              v-for="(line, li) in valueLines(fd.new)"
              :key="'n' + li"
              class="flex gap-2 px-3 py-0.5 bg-green-950/30 text-green-300 whitespace-pre-wrap break-words"
            >
              <span class="select-none text-green-500/70">+</span>
              <span class="flex-1">{{ line || ' ' }}</span>
            </div>
          </div>
        </div>
      </template>

      <p v-else class="text-sm text-gray-500 italic">
        No placeholder changes for this comparison.
      </p>
    </div>

    <!-- Changes Made -->
    <div v-else-if="activeTab === 'changes'" class="p-5 space-y-2">
      <!-- what the first call found, and the posting it was given -->
      <div
        v-if="keywords.length || pipeline.latestOutput.posting_clean"
        class="rounded-lg border border-gray-800 bg-gray-900/60 px-3 py-2 space-y-2"
      >
        <div v-if="keywords.length">
          <p class="text-[10px] uppercase tracking-wider text-gray-500 mb-1">
            Key words identified
            <span class="normal-case tracking-normal text-gray-600">· page-fit retries try to keep these</span>
          </p>
          <div class="flex flex-wrap gap-1">
            <span
              v-for="kw in keywords"
              :key="kw"
              class="text-[11px] px-1.5 py-0.5 rounded border"
              :class="missingKeywords.has(kw)
                ? 'border-amber-800/60 bg-amber-950/40 text-amber-300'
                : 'border-blue-900/60 bg-blue-950/40 text-blue-200'"
              :title="missingKeywords.has(kw) ? 'Not in the final resume' : 'In the final resume'"
            >{{ kw }}</span>
          </div>
        </div>
        <div v-if="pipeline.latestOutput.posting_clean">
          <button
            type="button"
            class="text-[11px] text-gray-400 hover:text-gray-200 transition-colors"
            @click="showPosting = !showPosting"
          >
            {{ showPosting ? 'Hide' : 'Show' }} the job posting as the LLM saw it
          </button>
          <span class="text-[10px] text-gray-600 ml-1.5">({{ declutterLabel }})</span>
          <pre
            v-if="showPosting"
            class="mt-1 max-h-64 overflow-y-auto whitespace-pre-wrap text-[11px] text-gray-300 bg-gray-950/60 rounded p-2"
          >{{ pipeline.latestOutput.posting_clean }}</pre>
        </div>
      </div>

      <!-- multi-stage log -->
      <template v-if="log.length">
        <div
          v-for="(entry, idx) in log"
          :key="idx"
          class="rounded-lg border border-gray-800 bg-gray-900/60"
        >
          <button
            class="w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-gray-800/40 transition-colors rounded-t-lg"
            @click="toggle(idx)"
          >
            <span
              class="text-[10px] font-semibold uppercase tracking-wider px-1.5 py-0.5 rounded border"
              :class="stageBadgeClass(entry.stage)"
            >Stage {{ idx + 1 }}</span>
            <span class="text-sm text-gray-300 flex-1 truncate">{{ entry.label }}</span>
            <span
              v-if="entry.page_count != null && entry.target_pages != null"
              class="text-[10px] text-gray-500"
            >{{ entry.page_count }}p / target {{ entry.target_pages }}p</span>
            <span class="text-gray-600 text-xs select-none">{{ isOpen(idx) ? '▾' : '▸' }}</span>
          </button>
          <div
            v-if="isOpen(idx)"
            class="px-4 pb-3 pt-1 border-t border-gray-800/60 space-y-2"
          >
            <!-- high-level summary (2-3 sentences) above the per-key list -->
            <div
              v-if="entry.summary"
              class="rounded border border-blue-900/60 bg-blue-950/30 px-3 py-2"
            >
              <p class="text-[10px] uppercase tracking-wider text-blue-400 mb-0.5">Summary</p>
              <p class="text-sm text-blue-100/90 leading-relaxed">{{ entry.summary }}</p>
            </div>
            <p
              v-if="entry.text"
              class="text-sm text-gray-300 leading-relaxed whitespace-pre-wrap"
            >{{ entry.text }}</p>
            <p v-else-if="!entry.summary" class="text-xs text-gray-600 italic">(empty summary returned for this stage)</p>
          </div>
        </div>
      </template>

      <!-- legacy single-string fallback (older outputs without changes_log) -->
      <template v-else-if="pipeline.latestOutput.changes_made || pipeline.latestOutput.changes_summary">
        <div
          v-if="pipeline.latestOutput.changes_summary"
          class="rounded border border-blue-900/60 bg-blue-950/30 px-3 py-2"
        >
          <p class="text-[10px] uppercase tracking-wider text-blue-400 mb-0.5">Summary</p>
          <p class="text-sm text-blue-100/90 leading-relaxed">{{ pipeline.latestOutput.changes_summary }}</p>
        </div>
        <p
          v-if="pipeline.latestOutput.changes_made"
          class="text-sm text-gray-300 leading-relaxed whitespace-pre-wrap"
        >{{ pipeline.latestOutput.changes_made }}</p>
      </template>

      <p v-else class="text-sm text-gray-500 italic">No changes summary returned.</p>
    </div>
    </div>
  </div>
</template>
