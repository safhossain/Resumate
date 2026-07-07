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
/** Page constraints only make sense for paged formats (docx/tex). */
const clPaged = computed(
  () => clUploaded.value && (cl.value?.file_format === 'docx' || cl.value?.file_format === 'tex'),
)

async function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  uploadError.value = null
  try {
    await session.uploadCoverLetter(file)
  } catch (err: unknown) {
    uploadError.value = err instanceof Error ? err.message : String(err)
  }
}

async function onRemove() {
  uploadError.value = null
  try {
    await session.removeCoverLetter()
    pipeline.latestClOutput = null
  } catch (err: unknown) {
    uploadError.value = err instanceof Error ? err.message : String(err)
  }
}
</script>

<template>
  <div class="p-4 border-b border-gray-800">
    <p class="text-xs text-gray-500 uppercase tracking-wider mb-2">Cover Letter</p>

    <!-- no upload yet -->
    <template v-if="!clUploaded">
      <button
        class="w-full px-3 py-1.5 rounded text-xs font-medium bg-teal-600/20 text-teal-300 hover:bg-teal-600/40 transition-colors disabled:opacity-50"
        :disabled="session.isUploadingCl"
        @click="fileInput?.click()"
      >
        {{ session.isUploadingCl ? 'Uploading…' : 'Upload cover letter (.docx / .txt / .tex)' }}
      </button>
      <input
        ref="fileInput"
        type="file"
        accept=".docx,.txt,.tex"
        class="hidden"
        @change="onFileChange"
      />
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
          class="text-gray-600 hover:text-red-400 text-xs flex-shrink-0 transition-colors"
          title="Remove cover letter"
          @click="onRemove"
        >✕</button>
      </div>

      <p v-if="session.clHasJinjaHazards" class="text-[10px] text-red-400 mt-1.5 leading-relaxed">
        This cover letter contains template markers — generation is disabled.
        Remove them from the source file and re-upload.
      </p>

      <button
        class="mt-2 w-full px-3 py-1 rounded text-[11px] font-medium transition-colors"
        :class="session.viewingCoverLetter
          ? 'bg-gray-700 text-gray-300'
          : 'bg-gray-800 text-gray-400 hover:bg-gray-700 hover:text-gray-200'"
        @click="session.activeDoc = session.viewingCoverLetter ? 'resume' : 'cover_letter'"
      >
        {{ session.viewingCoverLetter ? 'Back to resume' : 'View & mark placeholders' }}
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

    <!-- auto-generate toggle (applies with or without an upload) -->
    <label
      class="mt-2.5 flex items-center gap-1.5 text-xs text-gray-400 cursor-pointer select-none"
      title="Start cover-letter generation automatically after each resume tailoring output"
    >
      <input
        v-model="pipeline.autoGenCl"
        type="checkbox"
        class="accent-teal-500 w-3.5 h-3.5"
      />
      Auto-Generate Cover Letter
    </label>

    <p v-if="uploadError" class="text-[10px] text-red-400 mt-1.5 break-words">{{ uploadError }}</p>
  </div>
</template>
