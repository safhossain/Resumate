<script setup lang="ts">
/**
 * Asks for a session name when a new upload's auto-name is already taken.
 * Session names are unique; **Generate** adds a date-time suffix. The server
 * re-checks on upload, and a 409 comes back here as `serverError`.
 */
import { computed, nextTick, ref, watch } from 'vue'
import { useSessionStore } from '../stores/session'
import {
  SESSION_NAME_MAX,
  cleanSessionName,
  generatedSessionName,
  sessionNameProblem,
} from '../utils/sessionNames'

const props = defineProps<{
  open: boolean
  /** The uploaded file's name (shown for context). */
  filename: string
  /** The auto-name that was taken; also the base for Generate. */
  suggestedName: string
  /** Message from a refused upload (e.g. the server's 409). */
  serverError: string | null
  busy: boolean
}>()

const emit = defineEmits<{
  confirm: [name: string]
  cancel: []
}>()

const session = useSessionStore()
const dialog = ref<HTMLDialogElement | null>(null)
const input = ref<HTMLInputElement | null>(null)
const name = ref('')
/** The name the server last refused, so its message hides once edited. */
const refusedName = ref<string | null>(null)

const problem = computed(() =>
  sessionNameProblem(name.value, (n) => session.isSessionNameTaken(n)),
)
const shownError = computed(() => {
  if (problem.value) return problem.value
  if (props.serverError && refusedName.value === cleanSessionName(name.value)) return props.serverError
  return null
})
const canCreate = computed(() => !props.busy && !shownError.value)

watch(
  () => props.open,
  async (open) => {
    if (open) {
      name.value = props.suggestedName
      refusedName.value = null
      if (!dialog.value?.open) dialog.value?.showModal()
      await nextTick()
      input.value?.select()
    } else if (dialog.value?.open) {
      dialog.value.close()
    }
  },
)

watch(
  () => props.serverError,
  async (err) => {
    if (!err) return
    refusedName.value = cleanSessionName(name.value)
    await nextTick()
    input.value?.select()
  },
)

function generate() {
  name.value = generatedSessionName(props.suggestedName, (n) => session.isSessionNameTaken(n))
  input.value?.focus()
}

function submit() {
  if (!canCreate.value) return
  emit('confirm', cleanSessionName(name.value))
}

function onCancel(e: Event) {
  // Esc: let the parent close it so `open` stays the source of truth.
  e.preventDefault()
  if (!props.busy) emit('cancel')
}
</script>

<template>
  <dialog
    ref="dialog"
    aria-labelledby="name-session-title"
    aria-describedby="name-session-description"
    class="fixed inset-0 m-auto w-[calc(100%_-_2rem)] max-w-md rounded-lg border border-gray-700 bg-gray-900 p-5 text-gray-200 shadow-xl backdrop:bg-black/60"
    @cancel="onCancel"
  >
    <form @submit.prevent="submit">
      <h2 id="name-session-title" class="text-base font-semibold">Name this session</h2>
      <p id="name-session-description" class="mt-2 text-sm text-gray-400">
        A session named <span class="text-gray-200">“{{ suggestedName }}”</span> already exists,
        and session names must be unique. Choose a different name for
        <span class="text-gray-300 break-all">{{ filename }}</span>.
      </p>

      <label for="name-session-input" class="mt-4 block text-xs text-gray-400">Session name</label>
      <div class="mt-1 flex gap-2">
        <input
          id="name-session-input"
          ref="input"
          v-model="name"
          type="text"
          :maxlength="SESSION_NAME_MAX"
          autocomplete="off"
          spellcheck="false"
          :aria-invalid="!!shownError"
          aria-describedby="name-session-error"
          class="min-w-0 flex-1 rounded-md border bg-gray-950 px-2.5 py-1.5 text-sm text-gray-100 outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
          :class="shownError ? 'border-red-700' : 'border-gray-700'"
        />
        <button
          type="button"
          title="Add the current date and time to the file name"
          class="cursor-pointer rounded-md border border-gray-700 px-3 py-1.5 text-sm text-gray-200 hover:bg-gray-800 focus-visible:ring-2 focus-visible:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="busy"
          @click="generate"
        >Generate</button>
      </div>
      <p id="name-session-error" class="mt-1.5 min-h-4 text-xs text-red-400" aria-live="polite">
        {{ shownError ?? '' }}
      </p>

      <div class="mt-4 flex justify-end gap-2">
        <button
          type="button"
          class="cursor-pointer rounded-md px-3 py-1.5 text-sm text-gray-300 hover:bg-gray-800 focus-visible:ring-2 focus-visible:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="busy"
          @click="emit('cancel')"
        >Cancel</button>
        <button
          type="submit"
          class="cursor-pointer rounded-md bg-blue-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-blue-500 focus-visible:ring-2 focus-visible:ring-blue-500 disabled:cursor-not-allowed disabled:bg-gray-800 disabled:text-gray-500"
          :disabled="!canCreate"
        >{{ busy ? 'Creating…' : 'Create session' }}</button>
      </div>
    </form>
  </dialog>
</template>
