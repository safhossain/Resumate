<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useSessionStore } from '../stores/session'
import { usePipelineStore } from '../stores/pipeline'
import { showFlash } from '../utils/flash'
import { parseApiError } from '../utils/apiError'
import {
  SESSION_NAME_MAX,
  cleanSessionName,
  defaultSessionName,
  sessionNameProblem,
} from '../utils/sessionNames'
import NameSessionDialog from './NameSessionDialog.vue'

const session = useSessionStore()
const pipeline = usePipelineStore()
const dragOver = ref(false)
const expanded = ref(true)

/* ── naming a new upload ─────────────────────────────────────────── */
/** A dropped file waiting for a free session name (dialog open). */
const pendingUpload = ref<{ file: File; suggested: string; parseeFile?: File } | null>(null)
const uploadNameError = ref<string | null>(null)

/* ── Parsee sessions: two .docx files (docs/PARSEE_RESUME.md) ─────── */
/** Upload mode: one resume, or a RecruiterResume + ParseeResume pair. */
const parseeMode = ref(false)
/** The RecruiterResume picked first, waiting for its ParseeResume. */
const recruiterFile = ref<File | null>(null)

function setParseeMode(on: boolean) {
  parseeMode.value = on
  recruiterFile.value = null
}

const errorStatus = parseApiError

function toggleExpanded() {
  expanded.value = !expanded.value
  dragOver.value = false
}

function onDrop(e: DragEvent) {
  dragOver.value = false
  if (!expanded.value) return
  const file = e.dataTransfer?.files[0]
  if (file) handleFile(file)
}

function onFileInput(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) handleFile(file)
  input.value = ''
}

async function handleFile(file: File) {
  if (session.isUploading || pendingUpload.value) return
  let parseeFile: File | undefined
  if (parseeMode.value) {
    if (!file.name.toLowerCase().endsWith('.docx')) {
      showFlash('A Parsee session needs two .docx files.', 'error')
      return
    }
    if (!recruiterFile.value) {
      recruiterFile.value = file // now pick the ParseeResume
      return
    }
    parseeFile = file
    file = recruiterFile.value
  }
  // Refresh the list so the duplicate check sees every saved session.
  await session.loadSessions()
  const suggested = defaultSessionName(file.name)
  if (session.isSessionNameTaken(suggested)) {
    uploadNameError.value = null
    pendingUpload.value = { file, suggested, parseeFile }
    return
  }
  await uploadAs(file, suggested, parseeFile)
}

/** Upload under *name*; a refused name (409) opens or updates the dialog. */
async function uploadAs(file: File, name: string, parseeFile?: File) {
  await pipeline.flushSessionText()
  try {
    await session.upload(file, name, parseeFile)
  } catch (err: unknown) {
    const { status, message } = errorStatus(err)
    if (status === 409) {
      // Another session took the name meanwhile: ask again.
      await session.loadSessions()
      pendingUpload.value = pendingUpload.value ?? { file, suggested: name, parseeFile }
      uploadNameError.value = message
    } else {
      showFlash(`Upload failed: ${message}`, 'error')
    }
    return
  }
  pendingUpload.value = null
  uploadNameError.value = null
  recruiterFile.value = null
  pipeline.reset()
}

function cancelUpload() {
  pendingUpload.value = null
  uploadNameError.value = null
  recruiterFile.value = null
}

/* ── replace the resume file, keeping placeholders ──────────────── */
const replaceInput = ref<HTMLInputElement | null>(null)
const replacing = ref(false)

function onReplaceClick() {
  if (pipeline.isRunning || replacing.value) return
  replaceInput.value?.click()
}

async function onReplaceFile(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  replacing.value = true
  try {
    session.activeDoc = 'resume'
    const report = await session.replaceFile('resume', file)
    if (report) {
      const left = report.counts.detached
      showFlash(
        left
          ? `File replaced. ${left} placeholder${left === 1 ? '' : 's'} need${left === 1 ? 's' : ''} re-marking.`
          : 'File replaced. All placeholders carried over.',
        left ? 'warning' : 'info',
      )
    }
  } catch (err: unknown) {
    showFlash(`Replace failed: ${errorStatus(err).message}`, 'error')
  } finally {
    replacing.value = false
  }
}

/* ── renaming saved sessions ─────────────────────────────────────── */
const renamingId = ref<string | null>(null)
const renameDraft = ref('')
const renameError = ref<string | null>(null)
const renameBusy = ref(false)
// Set inside v-for, so Vue fills it as an array.
const renameInput = ref<HTMLInputElement[]>([])

const renameProblem = computed(() =>
  renamingId.value
    ? sessionNameProblem(renameDraft.value, (n) => session.isSessionNameTaken(n, renamingId.value))
    : null,
)

async function startRename(id: string, current: string) {
  renamingId.value = id
  renameDraft.value = current
  renameError.value = null
  await nextTick()
  renameInput.value[0]?.select()
}

function cancelRename() {
  if (renameBusy.value) return
  renamingId.value = null
  renameError.value = null
}

async function commitRename() {
  const id = renamingId.value
  if (!id || renameBusy.value) return
  const current = session.savedSessions.find((s) => s.session_id === id)?.name ?? ''
  const name = cleanSessionName(renameDraft.value)
  if (name === current) return cancelRename()
  if (renameProblem.value) {
    renameError.value = renameProblem.value
    return
  }
  renameBusy.value = true
  try {
    await session.renameSession(id, name)
    renamingId.value = null
    renameError.value = null
  } catch (err: unknown) {
    const { status, message } = errorStatus(err)
    if (status === 409) await session.loadSessions()
    renameError.value = message
  } finally {
    renameBusy.value = false
  }
}

/** Blur cancels, like placeholder rename (Enter is the only commit). */
function onRenameBlur() {
  if (!renameBusy.value) cancelRename()
}

async function openSession(id: string) {
  await pipeline.flushSessionText()
  pipeline.reset()
  await session.loadSession(id)
}
</script>

<template>
  <div class="p-4 border-b border-gray-800">
    <!-- upload dropzone -->
    <div
      class="relative rounded-lg transition-colors"
      :class="expanded && [
        'border-2 border-dashed p-6 text-center',
        dragOver ? 'border-blue-400 bg-blue-500/10' : 'border-gray-700 hover:border-gray-500',
      ]"
      @dragover.prevent="dragOver = expanded"
      @dragleave="dragOver = false"
      @drop.prevent="onDrop"
    >
      <button
        type="button"
        aria-label="Upload and saved sessions"
        :aria-expanded="expanded"
        aria-controls="session-upload session-details"
        :title="expanded ? 'Collapse upload and saved sessions' : 'Expand upload and saved sessions'"
        class="flex items-center rounded-md text-gray-400 hover:bg-gray-800 hover:text-gray-200 cursor-pointer transition-colors focus-visible:ring-2 focus-visible:ring-blue-500"
        :class="expanded
          ? 'absolute right-1.5 top-1.5 size-6 justify-center'
          : 'w-full justify-between border border-gray-800 px-2.5 py-1.5 text-xs'"
        @click="toggleExpanded"
      >
        <span v-if="!expanded">Upload · Saved sessions</span>
        <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path :d="expanded ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'" />
        </svg>
      </button>

      <div id="session-upload" v-show="expanded">
        <div v-if="session.isUploading" class="text-gray-400 text-sm animate-pulse">
          Processing…
        </div>
        <div v-else-if="!parseeMode">
          <p class="text-sm text-gray-400 mb-2">
            Drop a <span class="text-gray-200 font-medium">.docx</span>,
            <span class="text-gray-200 font-medium">.txt</span>, or
            <span class="text-gray-200 font-medium">.tex</span> file
          </p>
          <label class="inline-block px-3 py-1.5 bg-gray-800 hover:bg-gray-700 text-sm rounded cursor-pointer transition-colors">
            Browse
            <!-- KNOB-MIRROR formats.upload: resume file picker filter -->
            <input type="file" accept=".docx,.txt,.tex" class="hidden" @change="onFileInput" />
          </label>
        </div>
        <!-- Parsee session: RecruiterResume first, then ParseeResume -->
        <div v-else>
          <p class="text-sm text-gray-400 mb-2">
            <template v-if="!recruiterFile">
              Step 1 of 2: drop the <span class="text-gray-200 font-medium">RecruiterResume</span>
              <span class="block text-[11px] text-gray-500">the copy a recruiter reads (.docx)</span>
            </template>
            <template v-else>
              Step 2 of 2: drop the <span class="text-violet-300 font-medium">ParseeResume</span>
              <span class="block text-[11px] text-gray-500">the copy the ATS parses (.docx)</span>
            </template>
          </p>
          <label class="inline-block px-3 py-1.5 bg-gray-800 hover:bg-gray-700 text-sm rounded cursor-pointer transition-colors">
            Browse
            <input type="file" accept=".docx" class="hidden" @change="onFileInput" />
          </label>
          <p v-if="recruiterFile" class="mt-2 text-[11px] text-gray-500">
            Recruiter: <span class="text-gray-300">{{ recruiterFile.name }}</span>
            <button
              type="button"
              class="ml-1 cursor-pointer text-gray-500 hover:text-gray-300"
              title="Choose a different RecruiterResume"
              @click="recruiterFile = null"
            >change</button>
          </p>
        </div>
        <label
          class="mt-3 flex items-center justify-center gap-1.5 text-[11px] text-gray-500 cursor-pointer select-none"
          title="Two .docx files per tailoring: a RecruiterResume for people and a ParseeResume for the ATS's autofill (Workday). The ParseeResume mirrors the RecruiterResume by placeholder key name."
        >
          <input
            type="checkbox"
            class="accent-violet-500 w-3 h-3"
            :checked="parseeMode"
            :disabled="session.isUploading"
            @change="setParseeMode(($event.target as HTMLInputElement).checked)"
          />
          Two files (Recruiter + Parsee)
        </label>
      </div>
    </div>

    <div id="session-details" v-show="expanded">
      <!-- current session -->
      <div v-if="session.hasSession" class="mt-3 text-xs text-gray-500">
        <span class="text-gray-300" :title="`File: ${session.originalFilename}`">{{ session.sessionName || session.originalFilename }}</span>
        <span class="ml-1.5 px-1.5 py-0.5 bg-gray-800 rounded text-gray-400 uppercase text-[10px]">
          {{ session.fileFormat }}
        </span>
        <span
          v-if="session.isParseeSession"
          class="ml-1 px-1.5 py-0.5 rounded bg-violet-900/40 text-violet-300 text-[10px]"
          :title="`ParseeResume: ${session.parsee?.original_filename ?? ''}`"
        >Parsee</span>
        <button
          type="button"
          class="ml-1.5 cursor-pointer rounded px-1.5 py-0.5 text-[10px] text-gray-400 hover:bg-gray-800 hover:text-gray-200 disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="pipeline.isRunning || replacing"
          :title="pipeline.isRunning
            ? 'Wait for the run to finish'
            : `Swap in an edited copy of this ${session.isParseeSession ? 'RecruiterResume' : 'resume'} (.${session.fileFormat}); placeholders carry over where the text still matches`"
          @click="onReplaceClick"
        >{{ replacing ? 'Replacing…' : 'Replace file…' }}</button>
        <input
          ref="replaceInput"
          type="file"
          class="hidden"
          :accept="`.${session.fileFormat}`"
          @change="onReplaceFile"
        />
      </div>

      <!-- saved sessions: loading / error states (API may still be starting) -->
      <div
        v-if="session.isLoadingSessions && !session.savedSessions.length"
        class="mt-4 text-xs text-gray-500 animate-pulse"
      >
        Loading sessions…
      </div>
      <div
        v-else-if="session.sessionsError && !session.savedSessions.length"
        class="mt-4 flex items-center justify-between text-xs text-red-400/80"
      >
        <span>Could not load sessions.</span>
        <button
          class="text-gray-400 hover:text-gray-200 transition-colors"
          @click="session.bootstrap()"
        >
          Retry
        </button>
      </div>

      <!-- saved sessions -->
      <div v-if="session.savedSessions.length" class="mt-4">
        <div class="flex items-center justify-between mb-1.5">
          <p class="text-xs text-gray-500 uppercase tracking-wider">Saved sessions</p>
          <button
            class="text-[10px] text-red-500/70 hover:text-red-400 transition-colors"
            @click="session.removeAllSessions()"
          >
            Delete all
          </button>
        </div>
        <ul class="space-y-1 max-h-32 overflow-y-auto">
          <li
            v-for="s in session.savedSessions"
            :key="s.session_id"
            class="group flex items-center justify-between text-sm px-2 py-1 rounded hover:bg-gray-800/60 cursor-pointer transition-colors"
            :class="{ 'bg-gray-800': s.session_id === session.sessionId }"
            :title="renamingId === s.session_id ? undefined : `File: ${s.original_filename}\nUpdated: ${new Date(s.updated_at).toLocaleString()}`"
            @click="renamingId !== s.session_id && openSession(s.session_id)"
          >
            <!-- inline rename: Enter saves; Esc, click-away or blur cancels -->
            <div v-if="renamingId === s.session_id" class="min-w-0 flex-1" @click.stop>
              <input
                ref="renameInput"
                v-model="renameDraft"
                type="text"
                :maxlength="SESSION_NAME_MAX"
                :aria-label="`Rename ${s.name}`"
                :aria-invalid="!!(renameError || renameProblem)"
                :disabled="renameBusy"
                spellcheck="false"
                class="w-full rounded border bg-gray-950 px-1.5 py-0.5 text-sm text-gray-100 outline-none focus-visible:ring-1 focus-visible:ring-blue-500"
                :class="renameError || renameProblem ? 'border-red-700' : 'border-gray-700'"
                @keydown.enter.prevent="commitRename"
                @keydown.esc.prevent="cancelRename"
                @blur="onRenameBlur"
              />
              <p v-if="renameError || renameProblem" class="mt-0.5 text-[10px] leading-tight text-red-400">
                {{ renameError || renameProblem }}
              </p>
            </div>
            <template v-else>
              <span class="flex min-w-0 items-center gap-1.5">
                <span class="truncate">{{ s.name }}</span>
                <span
                  v-if="s.session_type === 'parsee'"
                  class="flex-shrink-0 rounded bg-violet-500/15 px-1 text-[10px] text-violet-300"
                  title="Parsee session: RecruiterResume + ParseeResume"
                >Parsee</span>
                <span
                  v-if="session.duplicateNameIds.has(s.session_id)"
                  class="flex-shrink-0 rounded bg-amber-500/15 px-1 text-[10px] text-amber-300"
                  title="Another saved session has the same name. Rename one of them (pencil button) so they are easy to tell apart."
                >duplicate name</span>
              </span>
            </template>
            <div v-if="renamingId !== s.session_id" class="flex items-center gap-1.5 flex-shrink-0 ml-2">
              <span class="text-[10px] text-gray-600">
                {{ s.placeholder_count }} ph
              </span>
              <button
                type="button"
                :aria-label="`Rename ${s.name}`"
                title="Rename session"
                class="flex size-5 items-center justify-center rounded text-gray-500 opacity-0 group-hover:opacity-100 focus-visible:opacity-100 hover:text-gray-200 transition-all cursor-pointer focus-visible:ring-2 focus-visible:ring-blue-500"
                @click.stop="startRename(s.session_id, s.name)"
              >
                <svg aria-hidden="true" class="size-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M12 20h9" />
                  <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" />
                </svg>
              </button>
              <button
                type="button"
                :aria-label="`Star ${s.name}`"
                :aria-pressed="s.starred"
                :aria-disabled="session.pendingSessionStars.has(s.session_id)"
                :title="s.starred ? 'Unstar session' : 'Star session'"
                class="flex size-5 items-center justify-center rounded cursor-pointer transition-colors hover:text-amber-300 focus-visible:ring-2 focus-visible:ring-blue-500 aria-disabled:cursor-wait"
                :class="s.starred ? 'text-amber-400' : 'text-gray-500'"
                @click.stop="session.toggleSessionStar(s.session_id)"
              >
                <svg aria-hidden="true" class="size-3.5" viewBox="0 0 24 24" :fill="s.starred ? 'currentColor' : 'none'" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9L12 3Z" />
                </svg>
              </button>
              <button
                class="text-gray-700 hover:text-red-400 opacity-0 group-hover:opacity-100 transition-all text-xs"
                title="Delete session"
                @click.stop="session.removeSession(s.session_id)"
              >
                ✕
              </button>
            </div>
          </li>
        </ul>
      </div>
    </div>

    <NameSessionDialog
      :open="!!pendingUpload"
      :filename="pendingUpload?.file.name ?? ''"
      :suggested-name="pendingUpload?.suggested ?? ''"
      :server-error="uploadNameError"
      :busy="session.isUploading"
      @confirm="(name) => pendingUpload && uploadAs(pendingUpload.file, name, pendingUpload.parseeFile)"
      @cancel="cancelUpload"
    />
  </div>
</template>
