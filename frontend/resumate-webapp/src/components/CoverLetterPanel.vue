<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import type { SavedCoverLetter } from '../api/client'
import { useSessionStore } from '../stores/session'
import { usePipelineStore } from '../stores/pipeline'
import { showFlash } from '../utils/flash'
import { parseApiError } from '../utils/apiError'
import {
  SESSION_NAME_MAX,
  cleanSessionName,
  sessionNameKey,
  sessionNameProblem,
} from '../utils/sessionNames'

const session = useSessionStore()
const pipeline = usePipelineStore()

const fileInput = ref<HTMLInputElement | null>(null)
const uploadError = ref<string | null>(null)

const cl = computed(() => session.coverLetter)
const clUploaded = computed(() => session.hasCoverLetterUpload)
const clBusy = computed(() => pipeline.isGeneratingCl)
/** Page constraints only make sense for paged formats (docx/tex). */
const clPaged = computed(
  () => clUploaded.value && (cl.value?.file_format === 'docx' || cl.value?.file_format === 'tex'),
)

/* Replace: keep placeholders (carry them over to the edited file) or start
 * fresh (new upload: placeholders and generated letters are cleared). */
const replaceDialog = ref<HTMLDialogElement | null>(null)
const keepInput = ref<HTMLInputElement | null>(null)
const replacing = ref(false)

async function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  uploadError.value = null
  try {
    await session.uploadCoverLetter(file)
    pipeline.latestClOutput = null
    pipeline.clError = null
  } catch (err: unknown) {
    uploadError.value = err instanceof Error ? err.message : String(err)
  }
}

function chooseKeep() {
  replaceDialog.value?.close()
  keepInput.value?.click()
}

function chooseFresh() {
  replaceDialog.value?.close()
  fileInput.value?.click()
}

async function onKeepFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  uploadError.value = null
  replacing.value = true
  try {
    session.activeDoc = 'cover_letter'
    const report = await session.replaceFile('cover_letter', file)
    if (report) {
      const left = report.counts.detached
      showFlash(
        left
          ? `Cover letter replaced. ${left} placeholder${left === 1 ? '' : 's'} need${left === 1 ? 's' : ''} re-marking.`
          : 'Cover letter replaced. All placeholders carried over.',
        left ? 'warning' : 'info',
      )
    }
  } catch (err: unknown) {
    uploadError.value = `Replace failed: ${parseApiError(err).message}`
  } finally {
    replacing.value = false
  }
}

function onUploadClick() {
  if (clBusy.value) return
  fileInput.value?.click()
}

function onReplaceClick() {
  if (clBusy.value || pipeline.isRunning) return
  replaceDialog.value?.showModal()
}

/* ── saved cover letters (library) ─────────────────────────────────
 * Every uploaded letter is saved; any session can use one, sharing its
 * placeholders. Generated letters stay per session. */
const savedOpen = ref(false)
const linkingId = ref<string | null>(null)
const renamingDocId = ref<string | null>(null)
const renameDraft = ref('')
const renameError = ref<string | null>(null)
const renameBusy = ref(false)
// Set inside v-for, so Vue fills it as an array.
const renameInput = ref<HTMLInputElement[]>([])

const sharedNote = computed(() => {
  const n = cl.value?.shared_session_count ?? 0
  return n ? `Also used by ${n} other session${n === 1 ? '' : 's'}: placeholder edits and file replaces apply there too.` : ''
})

function usedBy(doc: SavedCoverLetter): string {
  if (!doc.sessions.length) return 'Not used by any session'
  return `Used by: ${doc.sessions.map((s) => s.name).join(', ')}`
}

async function useSaved(doc: SavedCoverLetter) {
  if (renamingDocId.value === doc.document_id) return
  if (!session.hasSession || clBusy.value || pipeline.isRunning || linkingId.value) return
  if (cl.value?.document_id === doc.document_id) {
    session.activeDoc = 'cover_letter'
    return
  }
  const current = cl.value
  if (current && (current.uploaded || current.outputs?.length)) {
    const keeps = current.document_id ? ' The current one stays in Saved cover letters.' : ''
    const ok = window.confirm(
      `Use "${doc.name}" in this session?${keeps} Letters generated here from the current cover letter are removed.`,
    )
    if (!ok) return
  }
  linkingId.value = doc.document_id
  uploadError.value = null
  try {
    await session.linkCoverLetter(doc.document_id)
    pipeline.latestClOutput = null
    pipeline.clError = null
  } catch (err) {
    uploadError.value = `Could not use "${doc.name}": ${parseApiError(err).message}`
  } finally {
    linkingId.value = null
  }
}

const renameProblem = computed(() => {
  const id = renamingDocId.value
  if (!id) return null
  return sessionNameProblem(renameDraft.value, (n) =>
    session.savedCoverLetters.some((d) => d.document_id !== id && sessionNameKey(d.name) === sessionNameKey(n)),
  )?.replace('Another session', 'Another saved cover letter') ?? null
})

async function startRename(doc: SavedCoverLetter) {
  renamingDocId.value = doc.document_id
  renameDraft.value = doc.name
  renameError.value = null
  await nextTick()
  renameInput.value[0]?.select()
}

function cancelRename() {
  if (renameBusy.value) return
  renamingDocId.value = null
  renameError.value = null
}

async function commitRename() {
  const id = renamingDocId.value
  if (!id || renameBusy.value) return
  const current = session.savedCoverLetters.find((d) => d.document_id === id)?.name ?? ''
  const name = cleanSessionName(renameDraft.value)
  if (name === current) return cancelRename()
  if (renameProblem.value) {
    renameError.value = renameProblem.value
    return
  }
  renameBusy.value = true
  try {
    await session.renameSavedCoverLetter(id, name)
    renamingDocId.value = null
    renameError.value = null
  } catch (err) {
    renameError.value = parseApiError(err).message
  } finally {
    renameBusy.value = false
  }
}

async function deleteSaved(doc: SavedCoverLetter) {
  if (doc.sessions.length) return
  if (!window.confirm(`Delete the saved cover letter "${doc.name}"? Its file and placeholders are removed for good.`)) return
  try {
    await session.deleteSavedCoverLetter(doc.document_id)
  } catch (err) {
    showFlash(`Could not delete "${doc.name}": ${parseApiError(err).message}`, 'error')
    await session.loadSavedCoverLetters()
  }
}

async function onRemove() {
  if (clBusy.value) return
  uploadError.value = null
  try {
    await session.removeCoverLetter()
    pipeline.latestClOutput = null
    pipeline.clError = null
  } catch (err: unknown) {
    uploadError.value = err instanceof Error ? err.message : String(err)
  }
}
</script>

<template>
  <div class="p-4 border-b border-gray-800">
    <p class="text-xs text-gray-500 uppercase tracking-wider mb-2">Cover Letter</p>

    <!-- KNOB-MIRROR formats.upload: cover-letter file picker filter -->
    <input
      ref="fileInput"
      type="file"
      accept=".docx,.txt,.tex"
      class="hidden"
      @change="onFileChange"
    />
    <input
      ref="keepInput"
      type="file"
      class="hidden"
      :accept="cl?.file_format ? `.${cl.file_format}` : undefined"
      @change="onKeepFileChange"
    />

    <!-- no upload yet -->
    <template v-if="!clUploaded">
      <button
        class="w-full px-3 py-1.5 rounded text-xs font-medium bg-teal-600/20 text-teal-300 hover:bg-teal-600/40 transition-colors disabled:opacity-50"
        :disabled="session.isUploadingCl || clBusy"
        @click="onUploadClick"
      >
        {{ session.isUploadingCl ? 'Uploading…' : 'Upload cover letter (.docx / .txt / .tex)' }}
      </button>
      <p class="text-[10px] text-gray-600 mt-1.5 leading-relaxed">
        Optional — without an upload, <b class="text-gray-500">Generate Cover Letter</b>
        (available after tailoring) writes a fresh letter from scratch as a
        <b class="text-gray-500">.txt</b> file.
      </p>
    </template>

    <!-- uploaded -->
    <template v-else>
      <div class="flex items-center gap-2">
        <span class="px-1.5 py-0.5 rounded bg-teal-900/40 text-teal-300 text-[10px] font-semibold uppercase">
          {{ cl?.file_format }}
        </span>
        <span class="text-xs text-gray-300 truncate flex-1" :title="`File: ${cl?.original_filename ?? ''}`">
          {{ cl?.document_name || cl?.original_filename }}
        </span>
        <button
          class="text-gray-600 hover:text-red-400 text-xs flex-shrink-0 transition-colors disabled:opacity-50 disabled:pointer-events-none"
          :title="cl?.document_id
            ? 'Remove from this session (it stays in Saved cover letters)'
            : 'Remove cover letter'"
          :disabled="clBusy"
          @click="onRemove"
        >✕</button>
      </div>
      <p v-if="sharedNote" class="text-[10px] text-teal-300/70 mt-1 leading-relaxed">{{ sharedNote }}</p>

      <p v-if="session.clHasJinjaHazards" class="text-[10px] text-red-400 mt-1.5 leading-relaxed">
        This cover letter contains template markers — generation is disabled.
        Remove them from the source file and re-upload.
      </p>

      <button
        class="mt-2 w-full px-3 py-1 rounded text-[11px] font-medium transition-colors disabled:opacity-50 disabled:pointer-events-none"
        :class="session.viewingCoverLetter
          ? 'bg-gray-700 text-gray-300'
          : 'bg-gray-800 text-gray-400 hover:bg-gray-700 hover:text-gray-200'"
        @click="session.activeDoc = session.viewingCoverLetter ? 'resume' : 'cover_letter'"
      >
        {{ session.viewingCoverLetter ? 'Back to resume' : 'View & mark placeholders' }}
      </button>

      <button
        class="mt-1.5 w-full px-3 py-1 rounded text-[11px] font-medium bg-gray-800 text-gray-400 hover:bg-gray-700 hover:text-gray-200 transition-colors disabled:opacity-50 disabled:pointer-events-none"
        :disabled="session.isUploadingCl || clBusy || replacing || pipeline.isRunning"
        @click="onReplaceClick"
      >
        {{ session.isUploadingCl ? 'Uploading…' : replacing ? 'Replacing…' : 'Replace file…' }}
      </button>
      <p v-if="session.clDetachedSensitive.length" class="text-[10px] text-red-400 mt-1.5 leading-relaxed">
        Sensitive placeholder{{ session.clDetachedSensitive.length === 1 ? '' : 's' }}
        {{ session.clDetachedSensitive.join(', ') }} lost {{ session.clDetachedSensitive.length === 1 ? 'its' : 'their' }}
        place in the replaced file. Re-attach or discard before generating.
      </p>

      <!-- CL page constraints (paged formats only) -->
      <label v-if="clPaged" class="mt-2 flex items-center gap-1.5 text-xs text-gray-400">
        CL&nbsp;Pages
        <input
          :value="pipeline.clPages ?? ''"
          type="number"
          min="1"
          placeholder="—"
          class="w-14 bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-teal-500"
          @input="(e) => {
            const v = (e.target as HTMLInputElement).value
            pipeline.clPages = v ? parseInt(v) : null
          }"
        />
        <span class="text-[9px] text-gray-600">auto retries only</span>
      </label>
    </template>

    <!-- saved cover letters (library): use one here, rename, delete -->
    <div v-if="session.savedCoverLetters.length" class="mt-2.5">
      <button
        type="button"
        class="flex w-full items-center justify-between text-[11px] text-gray-400 hover:text-gray-200 cursor-pointer"
        :aria-expanded="savedOpen"
        aria-controls="saved-cover-letters"
        @click="savedOpen = !savedOpen"
      >
        <span>Saved cover letters ({{ session.savedCoverLetters.length }})</span>
        <svg aria-hidden="true" class="size-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path :d="savedOpen ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'" />
        </svg>
      </button>
      <ul v-show="savedOpen" id="saved-cover-letters" class="mt-1 space-y-1 max-h-32 overflow-y-auto">
        <li
          v-for="d in session.savedCoverLetters"
          :key="d.document_id"
          class="group flex items-center justify-between text-xs px-2 py-1 rounded hover:bg-gray-800/60 transition-colors"
          :class="[
            d.document_id === cl?.document_id ? 'bg-gray-800' : '',
            renamingDocId === d.document_id ? '' : 'cursor-pointer',
          ]"
          :title="renamingDocId === d.document_id ? undefined
            : `${d.document_id === cl?.document_id ? 'Used in this session' : 'Click to use in this session'}\nFile: ${d.original_filename ?? ''}\n${usedBy(d)}`"
          @click="useSaved(d)"
        >
          <!-- inline rename: Enter saves; Esc, click-away or blur cancels -->
          <div v-if="renamingDocId === d.document_id" class="min-w-0 flex-1" @click.stop>
            <input
              ref="renameInput"
              v-model="renameDraft"
              type="text"
              :maxlength="SESSION_NAME_MAX"
              :aria-label="`Rename ${d.name}`"
              :aria-invalid="!!(renameError || renameProblem)"
              :disabled="renameBusy"
              spellcheck="false"
              class="w-full rounded border bg-gray-950 px-1.5 py-0.5 text-xs text-gray-100 outline-none focus-visible:ring-1 focus-visible:ring-teal-500"
              :class="renameError || renameProblem ? 'border-red-700' : 'border-gray-700'"
              @keydown.enter.prevent="commitRename"
              @keydown.esc.prevent="cancelRename"
              @blur="cancelRename"
            />
            <p v-if="renameError || renameProblem" class="mt-0.5 text-[10px] leading-tight text-red-400">
              {{ renameError || renameProblem }}
            </p>
          </div>
          <template v-else>
            <span class="flex min-w-0 items-center gap-1.5">
              <span class="truncate text-gray-300">{{ d.name }}</span>
              <span
                v-if="d.document_id === cl?.document_id"
                class="flex-shrink-0 rounded bg-teal-900/40 px-1 text-[10px] text-teal-300"
              >in use</span>
              <span v-else-if="linkingId === d.document_id" class="flex-shrink-0 text-[10px] text-gray-500">…</span>
            </span>
            <div class="flex items-center gap-1.5 flex-shrink-0 ml-2">
              <span class="text-[10px] text-gray-600">{{ d.placeholder_count }} ph</span>
              <button
                type="button"
                :aria-label="`Rename ${d.name}`"
                title="Rename saved cover letter"
                class="flex size-5 items-center justify-center rounded text-gray-500 opacity-0 group-hover:opacity-100 focus-visible:opacity-100 hover:text-gray-200 transition-all cursor-pointer focus-visible:ring-2 focus-visible:ring-teal-500"
                @click.stop="startRename(d)"
              >
                <svg aria-hidden="true" class="size-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M12 20h9" />
                  <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" />
                </svg>
              </button>
              <button
                type="button"
                :aria-label="`Delete ${d.name}`"
                :aria-disabled="d.sessions.length > 0"
                :title="d.sessions.length
                  ? `Can't delete: used by ${d.sessions.map((s) => s.name).join(', ')}. Remove it from those sessions first.`
                  : 'Delete saved cover letter'"
                class="text-gray-700 opacity-0 group-hover:opacity-100 transition-all text-xs aria-disabled:cursor-not-allowed aria-[disabled=false]:hover:text-red-400"
                @click.stop="deleteSaved(d)"
              >✕</button>
            </div>
          </template>
        </li>
      </ul>
    </div>

    <!-- letter models: independent of the resume models -->
    <div class="mt-2.5 grid grid-cols-2 gap-2">
      <label class="flex flex-col gap-1 text-[11px] text-gray-400" title="Model that writes the cover letter">
        CL model
        <select
          v-model="pipeline.clModel"
          class="w-full bg-gray-800 border border-gray-700 rounded px-1.5 py-1 text-xs text-gray-200 focus:outline-none focus:ring-1 focus:ring-teal-500"
        >
          <option value="">resume's model</option>
          <option v-for="m in pipeline.models" :key="m.key" :value="m.key">
            {{ m.key }} ({{ m.tier }})
          </option>
        </select>
      </label>
      <label
        class="flex flex-col gap-1 text-[11px] text-gray-400"
        :class="clPaged ? '' : 'opacity-50'"
        :title="clPaged
          ? 'Model for the cover letter page-fit retries (they only trim to fit)'
          : 'Only used for paged (.docx / .tex) cover letters'"
      >
        CL retry model
        <select
          v-model="pipeline.clRetryModel"
          :disabled="!clPaged"
          class="w-full bg-gray-800 border border-gray-700 rounded px-1.5 py-1 text-xs text-gray-200 focus:outline-none focus:ring-1 focus:ring-teal-500 disabled:cursor-not-allowed"
        >
          <option value="">same as CL model</option>
          <option v-for="m in pipeline.models" :key="m.key" :value="m.key">
            {{ m.key }} ({{ m.tier }})
          </option>
        </select>
      </label>
    </div>

    <!-- the letter's own standing instructions (saved on the session) -->
    <label class="mt-2.5 block text-[11px] text-gray-400">
      Cover letter instructions
      <textarea
        v-model="pipeline.clInstructions"
        rows="3"
        placeholder="Optional. Saved with this session. Sent with cover-letter calls only (the resume's instruction boxes are not)."
        class="mt-1 w-full min-h-[60px] max-h-[240px] resize-y bg-gray-800/60 border border-gray-700 rounded-lg p-2 text-xs text-gray-200 placeholder-gray-600 focus:outline-none focus:ring-1 focus:ring-teal-500"
        @blur="pipeline.flushSessionText()"
      />
    </label>

    <!-- auto-generate toggle (applies with or without an upload) -->
    <label
      class="mt-2.5 flex items-center gap-1.5 text-xs text-gray-400 cursor-pointer select-none"
      title="Start cover-letter generation automatically after each resume tailoring output"
    >
      <input
        :checked="pipeline.autoGenCl"
        @change="pipeline.setAutoGenCl(($event.target as HTMLInputElement).checked)"
        type="checkbox"
        class="accent-teal-500 w-3.5 h-3.5"
      />
      Auto-Generate Cover Letter
    </label>

    <p v-if="uploadError" class="text-[10px] text-red-400 mt-1.5 break-words">{{ uploadError }}</p>

    <dialog
      ref="replaceDialog"
      aria-labelledby="cl-replace-title"
      class="fixed inset-0 m-auto w-[calc(100%_-_2rem)] max-w-md rounded-lg border border-gray-700 bg-gray-900 p-5 text-gray-200 shadow-xl backdrop:bg-black/60"
    >
      <h2 id="cl-replace-title" class="text-base font-semibold">Replace the cover letter file</h2>
      <div class="mt-3 space-y-2">
        <button
          type="button"
          autofocus
          class="w-full cursor-pointer rounded-md border border-teal-700/60 bg-teal-900/20 px-3 py-2 text-left hover:bg-teal-900/40 focus-visible:ring-2 focus-visible:ring-teal-500"
          @click="chooseKeep"
        >
          <span class="block text-sm font-semibold text-teal-200">Keep placeholders (recommended)</span>
          <span class="mt-0.5 block text-xs text-gray-400">
            For an edited copy of the same letter (.{{ cl?.file_format }}). Placeholders carry over
            where the text still matches; generated letters stay. You can undo it.
            <template v-if="cl?.shared_session_count">
              The {{ cl.shared_session_count }} other session{{ cl.shared_session_count === 1 ? '' : 's' }}
              using this letter get the new file too.
            </template>
          </span>
        </button>
        <button
          type="button"
          class="w-full cursor-pointer rounded-md border border-gray-700 px-3 py-2 text-left hover:bg-gray-800 focus-visible:ring-2 focus-visible:ring-blue-500"
          @click="chooseFresh"
        >
          <span class="block text-sm font-semibold text-gray-200">Start fresh</span>
          <span class="mt-0.5 block text-xs text-gray-400">
            For a different letter or format. It is saved as a new cover letter and used here
            <template v-if="cl?.document_id">(the current one stays in Saved cover letters)</template>.
            Letters generated in this session are cleared. Your resume is unchanged.
          </span>
        </button>
      </div>
      <div class="mt-4 flex justify-end">
        <button
          type="button"
          class="cursor-pointer rounded-md px-3 py-1.5 text-sm text-gray-300 hover:bg-gray-800 focus-visible:ring-2 focus-visible:ring-blue-500"
          @click="replaceDialog?.close()"
        >Cancel</button>
      </div>
    </dialog>
  </div>
</template>
