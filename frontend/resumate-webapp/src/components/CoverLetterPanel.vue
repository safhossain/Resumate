<script setup lang="ts">
import { computed, ref } from 'vue'
import { useSessionStore } from '../stores/session'
import { usePipelineStore } from '../stores/pipeline'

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

const REPLACE_CONFIRM =
  'Replace the cover letter file? All cover-letter placeholders and generated outputs will be cleared. Your resume is unchanged.'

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

function onUploadClick() {
  if (clBusy.value) return
  fileInput.value?.click()
}

function onReplaceClick() {
  if (clBusy.value) return
  if (!window.confirm(REPLACE_CONFIRM)) return
  fileInput.value?.click()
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
        <span class="text-xs text-gray-300 truncate flex-1" :title="cl?.original_filename ?? ''">
          {{ cl?.original_filename }}
        </span>
        <button
          class="text-gray-600 hover:text-red-400 text-xs flex-shrink-0 transition-colors disabled:opacity-50 disabled:pointer-events-none"
          title="Remove cover letter"
          :disabled="clBusy"
          @click="onRemove"
        >✕</button>
      </div>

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
        :disabled="session.isUploadingCl || clBusy"
        @click="onReplaceClick"
      >
        {{ session.isUploadingCl ? 'Uploading…' : 'Replace file…' }}
      </button>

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
  </div>
</template>
