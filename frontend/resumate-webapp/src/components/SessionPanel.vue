<script setup lang="ts">
import { ref } from 'vue'
import { useSessionStore } from '../stores/session'
import { usePipelineStore } from '../stores/pipeline'

const session = useSessionStore()
const pipeline = usePipelineStore()
const dragOver = ref(false)
const expanded = ref(true)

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
  await pipeline.flushAdditionalInstructions()
  pipeline.reset()
  await session.upload(file)
}

async function openSession(id: string) {
  await pipeline.flushAdditionalInstructions()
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
        <div v-else>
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
      </div>
    </div>

    <div id="session-details" v-show="expanded">
      <!-- current session -->
      <div v-if="session.hasSession" class="mt-3 text-xs text-gray-500">
        <span class="text-gray-300">{{ session.originalFilename }}</span>
        <span class="ml-1.5 px-1.5 py-0.5 bg-gray-800 rounded text-gray-400 uppercase text-[10px]">
          {{ session.fileFormat }}
        </span>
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
            @click="openSession(s.session_id)"
          >
            <span class="truncate">{{ s.name || s.original_filename }}</span>
            <div class="flex items-center gap-1.5 flex-shrink-0 ml-2">
              <span class="text-[10px] text-gray-600">
                {{ s.placeholder_count }} ph
              </span>
              <button
                type="button"
                :aria-label="`Star ${s.name || s.original_filename}`"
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
  </div>
</template>
