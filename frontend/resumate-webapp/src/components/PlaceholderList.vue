<script setup lang="ts">
import { ref, computed, watch, nextTick, onMounted, onUnmounted } from 'vue'
import { useSessionStore, sanitizeKey } from '../stores/session'
import { showFlash } from '../utils/flash'
import { parseApiError } from '../utils/apiError'
import { RESERVED_SENSITIVE_KEYS } from '../utils/reservedKeys'

const session = useSessionStore()

/* ── placeholders detached by a file replace ─────────────────────── */
const discarding = ref<string | null>(null)

async function discardDetached(key: string, type: string) {
  const what = type === 'sensitive'
    ? 'Its value is dropped, and the text it covered (if still in the file) is no longer protected.'
    : 'It will no longer be tailored.'
  if (!window.confirm(`Discard placeholder "${key}"? ${what}`)) return
  discarding.value = key
  try {
    await session.discardDetached(key)
  } catch (err) {
    showFlash(`Could not discard ${key}: ${parseApiError(err).message}`, 'error')
  } finally {
    discarding.value = null
  }
}

/* ── collapse / expand ────────────────────────────────────────────── */
const placeholdersOpen = ref(true)

/* ── autoscroll ───────────────────────────────────────────────────── */
const autoscroll = ref(true)
const listEl = ref<HTMLUListElement | null>(null)

/* ── resizable list height (drag the bar under the list) ───────────── */
// KNOB ui.placeholder_list.size: list's smallest max height (the default) and the share of the window it may grow to
const LIST_MIN_HEIGHT = 224 // px, the former max-h-56
const LIST_MAX_SHARE = 0.85
/** Max height of the list; page state only (resets on reload). */
const listMaxHeight = ref(LIST_MIN_HEIGHT)
let listDragStartY = 0
let listDragStartHeight = 0

function onListDragMove(e: MouseEvent) {
  const next = listDragStartHeight + (e.clientY - listDragStartY)
  const cap = Math.max(LIST_MIN_HEIGHT, window.innerHeight * LIST_MAX_SHARE)
  listMaxHeight.value = Math.round(Math.min(cap, Math.max(LIST_MIN_HEIGHT, next)))
}

function onListDragEnd() {
  document.removeEventListener('mousemove', onListDragMove)
  document.removeEventListener('mouseup', onListDragEnd)
  document.body.style.cursor = ''
  document.body.style.userSelect = ''
}

function startListDrag(e: MouseEvent) {
  e.preventDefault()
  listDragStartY = e.clientY
  // Start from the height on screen, so a short list grows from where it is.
  listDragStartHeight = Math.max(LIST_MIN_HEIGHT, listEl.value?.offsetHeight ?? LIST_MIN_HEIGHT)
  document.addEventListener('mousemove', onListDragMove)
  document.addEventListener('mouseup', onListDragEnd)
  document.body.style.cursor = 'ns-resize'
  document.body.style.userSelect = 'none'
}

onUnmounted(onListDragEnd)

watch(
  () => session.activePlaceholderList.length,
  async (length, before) => {
    if (length <= before || !autoscroll.value || !listEl.value) return
    await nextTick()
    // The list may have unmounted meanwhile (document switch, replace, undo).
    if (listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight
  },
)

/* ── scroll-into-view on highlight click ──────────────────────────────
 * When a highlight is clicked in the document viewer, the session store
 * emits a `scrollRequest`. Scroll the matching row to the top of the list;
 * the browser clamps scrollTop to its max, so rows near the bottom simply
 * become visible instead of being forced to the (impossible) top. */
watch(
  () => session.scrollRequest,
  async (req) => {
    if (!req) return
    if (!placeholdersOpen.value) placeholdersOpen.value = true
    await nextTick()
    const ul = listEl.value
    if (!ul) return
    let target: HTMLElement | null = null
    for (const child of Array.from(ul.children)) {
      if ((child as HTMLElement).dataset.phKey === req.key) {
        target = child as HTMLElement
        break
      }
    }
    if (!target) return
    const delta = target.getBoundingClientRect().top - ul.getBoundingClientRect().top
    ul.scrollTo({ top: ul.scrollTop + delta, behavior: 'smooth' })
  },
)

/* ── multi-select (Shift-click range, Ctrl/Cmd-click toggle) ──────── */
const selected = ref<Set<string>>(new Set())
/** Row a Shift-click range starts from: the last row clicked. */
let anchorKey: string | null = null

const selectedKeys = computed(() =>
  session.activePlaceholderList.map((p) => p.key).filter((k) => selected.value.has(k)),
)

function clearSelection() {
  if (selected.value.size) selected.value = new Set()
}

watch(
  () => [session.sessionId, session.activeDoc],
  () => {
    clearSelection()
    anchorKey = null
  },
)

/** Capture-phase row handler, so a modified click selects instead of renaming etc. */
function onRowSelectClick(key: string, e: MouseEvent) {
  const modified = e.shiftKey || e.ctrlKey || e.metaKey
  const t = e.target as HTMLElement
  // Modified clicks inside a text field keep their normal editing meaning.
  if (t.closest('input')) return
  if (!modified) {
    anchorKey = key
    // A plain click elsewhere on a row ends the selection.
    if (!t.closest('[data-drag-handle]')) clearSelection()
    return
  }
  e.preventDefault()
  e.stopPropagation()
  const keys = session.activePlaceholderList.map((p) => p.key)
  if (e.shiftKey) {
    const from = anchorKey && keys.includes(anchorKey) ? keys.indexOf(anchorKey) : keys.indexOf(key)
    const to = keys.indexOf(key)
    anchorKey = keys[from]
    selected.value = new Set(keys.slice(Math.min(from, to), Math.max(from, to) + 1))
  } else {
    const next = new Set(selected.value)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    selected.value = next
    anchorKey = key
  }
}

/** Stop Shift-click from highlighting page text (the handle must stay draggable). */
function onRowMouseDown(e: MouseEvent) {
  const t = e.target as HTMLElement
  if (e.shiftKey && !t.closest('input, [data-drag-handle]')) e.preventDefault()
}

const deleting = ref(false)

async function deleteSelected() {
  const keys = selectedKeys.value
  if (!keys.length || deleting.value) return
  const what = `${keys.length} placeholder${keys.length === 1 ? '' : 's'}`
  if (!window.confirm(`Remove ${what}?\n\n${keys.join(', ')}`)) return
  const sid = session.sessionId
  const doc = session.activeDoc
  deleting.value = true
  try {
    for (const key of keys) {
      // Never carry on into a session or document switched to meanwhile.
      if (session.sessionId !== sid || session.activeDoc !== doc) return
      await session.removePlaceholder(key)
    }
    clearSelection()
  } catch (err) {
    showFlash(`Could not remove placeholders: ${parseApiError(err).message}`, 'error')
  } finally {
    deleting.value = false
  }
}

/** A row's ✕: removes the whole selection when the row is part of one. */
function onRemoveClick(key: string) {
  if (selected.value.has(key) && selectedKeys.value.length > 1) void deleteSelected()
  else void session.removePlaceholder(key)
}

function onSelectionKeydown(e: KeyboardEvent) {
  if (!placeholdersOpen.value || !selectedKeys.value.length) return
  const t = e.target as HTMLElement | null
  if (t?.closest?.('input, textarea, select, [contenteditable="true"]')) return
  if (e.key === 'Escape') {
    clearSelection()
  } else if (e.key === 'Delete' || e.key === 'Backspace') {
    e.preventDefault()
    void deleteSelected()
  }
}

/* A press outside the list and its selection bar ends the selection. */
function onSelectionMouseDown(e: MouseEvent) {
  const t = e.target as HTMLElement | null
  if (!t?.closest?.('[data-ph-selection]')) clearSelection()
}

onMounted(() => {
  document.addEventListener('keydown', onSelectionKeydown)
  document.addEventListener('mousedown', onSelectionMouseDown)
})
onUnmounted(() => {
  document.removeEventListener('keydown', onSelectionKeydown)
  document.removeEventListener('mousedown', onSelectionMouseDown)
})

/* ── drag & drop reordering ───────────────────────────────────────── */
// `dragKey` arms the native `draggable` attribute on a single row so that a
// drag can only start from the grip handle (keeps text selection / inputs usable).
const dragKey = ref<string | null>(null)
/** Keys being dragged: the whole selection, or just the grabbed row. */
const dragKeys = ref<string[]>([])
/** Gap the rows would land in: 0 = above the first, length = below the last. */
const dropAt = ref<number | null>(null)

function armDrag(key: string) {
  dragKey.value = key
}

function onHandleMouseUp() {
  // Click without dragging: disarm so the row isn't left draggable.
  if (!dragKeys.value.length) dragKey.value = null
}

function onDragStart(key: string, e: DragEvent) {
  if (!selected.value.has(key)) clearSelection()
  dragKeys.value = selected.value.has(key) ? selectedKeys.value : [key]
  if (!e.dataTransfer) return
  e.dataTransfer.effectAllowed = 'move'
  e.dataTransfer.setData('text/plain', key) // Firefox requires data
  if (dragKeys.value.length > 1) {
    // Show how many rows are moving instead of a picture of just one.
    const badge = document.createElement('div')
    badge.textContent = `${dragKeys.value.length} placeholders`
    badge.style.cssText =
      'position:fixed;top:-100px;left:0;padding:4px 10px;border-radius:6px;' +
      'background:#2563eb;color:#fff;font-size:12px;'
    document.body.appendChild(badge)
    e.dataTransfer.setDragImage(badge, 0, 0)
    setTimeout(() => badge.remove())
  }
}

/** The list's order if the dragged rows were dropped into gap *at*. */
function orderAfterDrop(at: number): string[] {
  const keys = session.activePlaceholderList.map((p) => p.key)
  const moving = new Set(dragKeys.value)
  const rest = keys.filter((k) => !moving.has(k))
  const insert = keys.slice(0, at).filter((k) => !moving.has(k)).length
  rest.splice(insert, 0, ...keys.filter((k) => moving.has(k)))
  return rest
}

/* Tracked on the whole list so the gaps between rows accept a drop too. */
function onListDragOver(e: DragEvent) {
  if (!dragKeys.value.length || !listEl.value) return
  e.preventDefault()
  const rows = Array.from(listEl.value.children)
  const below = rows.findIndex((row) => {
    const r = row.getBoundingClientRect()
    return e.clientY < r.top + r.height / 2
  })
  const at = below === -1 ? rows.length : below
  // No line where dropping would leave the order as it is.
  const order = orderAfterDrop(at)
  const unchanged = session.activePlaceholderList.every((p, i) => p.key === order[i])
  dropAt.value = unchanged ? null : at
}

function onListDragLeave(e: DragEvent) {
  if (!listEl.value?.contains(e.relatedTarget as Node | null)) dropAt.value = null
}

function onListDrop(e: DragEvent) {
  if (!dragKeys.value.length) return
  e.preventDefault()
  if (dropAt.value !== null) session.reorderPlaceholders(orderAfterDrop(dropAt.value))
  resetDrag()
}

function resetDrag() {
  dragKey.value = null
  dragKeys.value = []
  dropAt.value = null
}

/* ── per-row rename state ─────────────────────────────────────────── */
const editingKey = ref<string | null>(null)
const editValue  = ref('')
const editError  = ref('')
const editInputEl = ref<HTMLInputElement | null>(null)
/** Briefly ignore row clicks right after dismissing a rename via outside-click. */
let suppressRowClickUntil = 0

// Function ref — only the single editing row renders this input (v-if), so it
// always points to the active field (a string ref inside v-for can be an array).
function setEditInputEl(el: unknown) {
  editInputEl.value = (el as HTMLInputElement | null) ?? null
}

async function startRename(key: string) {
  editingKey.value = key
  editValue.value  = key
  editError.value  = ''
  await nextTick()
  editInputEl.value?.focus()
  editInputEl.value?.select()
}

function onEditInput(raw: string) {
  editValue.value = raw
  const clean = sanitizeKey(raw)
  if (!clean) {
    editError.value = 'Key cannot be empty.'
  } else if (
    clean !== editingKey.value &&
    Object.keys(session.activePlaceholders).includes(clean)
  ) {
    editError.value = `'${clean}' already exists.`
  } else {
    editError.value = ''
  }
}

async function commitRename() {
  if (!editingKey.value) return
  const clean = sanitizeKey(editValue.value)
  if (!clean || editError.value) return
  if (clean === editingKey.value) { cancelRename(); return }
  try {
    const updated = await session.renamePlaceholder(editingKey.value, clean)
    if (updated?.reserved_note) showFlash(updated.reserved_note, 'info')
  } catch (e: unknown) {
    editError.value = e instanceof Error ? e.message : String(e)
    return
  }
  cancelRename()
}

function cancelRename() {
  editingKey.value = null
  editValue.value  = ''
  editError.value  = ''
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter')  commitRename()
  if (e.key === 'Escape') cancelRename()
}

/* Clicking anywhere outside the active rename field discards the edit —
 * covers non-focusable targets (plain text / gaps) that never fire `blur`. */
function onDocMouseDown(e: MouseEvent) {
  if (!editingKey.value) return
  const target = e.target as Node | null
  if (editInputEl.value && target && editInputEl.value.contains(target)) return
  cancelRename()
  suppressRowClickUntil = Date.now() + 250
}

onMounted(() => document.addEventListener('mousedown', onDocMouseDown))
onUnmounted(() => document.removeEventListener('mousedown', onDocMouseDown))

/* ── row click → scroll the matching highlight into view ──────────── */
function onRowClick(key: string, e: MouseEvent) {
  if (Date.now() < suppressRowClickUntil) return
  if (editingKey.value) return
  const t = e.target as HTMLElement | null
  // Ignore clicks on dedicated controls (rename trigger/field, type toggle,
  // drag grip, remove button, sensitive value field).
  if (t && typeof t.closest === 'function' && t.closest('button, input, a')) return
  session.requestScrollToHighlight(key)
}

/* ── placeholder download ────────────────────────────────────────── */
function downloadJson(obj: Record<string, string>, filename: string) {
  const blob = new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

function downloadPlaceholders() {
  const fields: Record<string, string> = {}
  const sensitiveFields: Record<string, string> = {}
  for (const ph of session.activePlaceholderList) {
    if (ph.type === 'tailor') {
      fields[ph.key] = ph.selected_text
    } else {
      sensitiveFields[ph.key] = ph.value ?? ph.selected_text
    }
  }
  if (Object.keys(fields).length) downloadJson(fields, 'fields.json')
  if (Object.keys(sensitiveFields).length) downloadJson(sensitiveFields, 'sensitive_fields.json')
}

/* ── ParseeResume links (Parsee sessions) ─────────────────────────── */
type ParseeLink = { label: string; cls: string; title: string } | null

/** How a ParseeResume row gets its value (null outside the ParseeResume). */
function parseeLink(key: string): ParseeLink {
  if (!session.viewingParsee) return null
  const links = session.parseeLinks
  if (links.mismatched.includes(key)) {
    return {
      label: 'type mismatch',
      cls: 'bg-red-500/20 text-red-300',
      title: 'Same key as a RecruiterResume placeholder of the other type (tailor vs sensitive). ' +
        'Tailor is blocked until both have the same type, or one is renamed.',
    }
  }
  if (links.mirrored.has(key)) {
    return {
      label: 'mirrors',
      cls: 'bg-teal-500/15 text-teal-300',
      title: 'Takes the RecruiterResume value of the same key (its first tailoring pass, before page fitting).',
    }
  }
  return {
    label: 'Parsee-only',
    cls: 'bg-violet-500/15 text-violet-300',
    title: 'Only in the ParseeResume. Tailor placeholders are written by a follow-up call that keeps the rest of the ParseeResume as read-only context.',
  }
}

/** A mirrored sensitive placeholder takes the RecruiterResume's value. */
function mirroredSensitive(key: string, type: string): boolean {
  return session.viewingParsee && type === 'sensitive' && session.parseeLinks.mirrored.has(key)
    && !session.parseeLinks.mismatched.includes(key)
}

/* ── auto-place mirrors (ParseeResume) ─────────────────────────────── */
const autoPlacing = ref(false)

async function autoPlaceMirrors() {
  if (autoPlacing.value) return
  const current = session.activePlaceholderList.length + session.activeDetached.length
  const recruiter = Object.keys(session.placeholders).length
  if (!recruiter) {
    showFlash('The RecruiterResume has no placeholders to mirror yet.', 'warning')
    return
  }
  const ok = window.confirm(
    'Auto-place mirror placeholders in the ParseeResume?\n\n' +
    `This DELETES ALL ${current} placeholder${current === 1 ? '' : 's'} currently in the ParseeResume ` +
    '(Parsee-only ones and any waiting to be re-marked included), then places a mirror of each of the ' +
    `RecruiterResume's ${recruiter} placeholder${recruiter === 1 ? '' : 's'} (sensitive ones included) ` +
    'where similar text is found. Placement is approximate: check it, and mark the rest by hand.\n\n' +
    'This cannot be undone.',
  )
  if (!ok) return
  autoPlacing.value = true
  try {
    const res = await session.autoPlaceParseeMirrors()
    if (!res) return
    const missing = res.not_found.length
      ? ` Not found: ${res.not_found.join(', ')}.`
      : ''
    showFlash(
      `Placed ${res.placed.length} of ${res.placed.length + res.not_found.length} mirrors.${missing}`,
      res.not_found.length ? 'warning' : 'info',
    )
  } catch (err) {
    showFlash(`Auto-place failed: ${parseApiError(err).message}`, 'error')
  } finally {
    autoPlacing.value = false
  }
}

async function onToggleType(key: string) {
  const updated = await session.togglePlaceholderType(key)
  if (updated?.reserved_note) showFlash(updated.reserved_note, 'info')
}
</script>

<template>
  <div
    v-if="session.activePlaceholderList.length || session.activeDetached.length || session.viewingParsee"
    class="p-4 border-b border-gray-800"
  >
    <div class="flex items-center justify-between gap-2" :class="placeholdersOpen ? 'mb-2' : ''">
      <div class="flex items-center gap-1.5 min-w-0">
        <p class="text-xs text-gray-500 uppercase tracking-wider">
          Placeholders
          <span
            v-if="session.viewingCoverLetter"
            class="ml-1 px-1.5 py-0.5 rounded bg-teal-900/40 text-teal-300 text-[9px] font-semibold normal-case tracking-normal"
          >cover letter</span>
          <span
            v-else-if="session.viewingParsee"
            class="ml-1 px-1.5 py-0.5 rounded bg-violet-900/40 text-violet-300 text-[9px] font-semibold normal-case tracking-normal"
            :title="`${session.parseeLinks.mirrored.size} mirror the RecruiterResume by key name; the rest are ParseeResume-only`"
          >ParseeResume</span>
        </p>
        <span
          v-if="!placeholdersOpen"
          class="text-[10px] text-gray-500 tabular-nums"
          :title="`${session.activePlaceholderList.length} placeholder${session.activePlaceholderList.length === 1 ? '' : 's'}`"
        >({{ session.activePlaceholderList.length }})</span>
        <span
          v-if="!placeholdersOpen && session.activeDetached.length"
          class="px-1 rounded bg-red-900/50 text-[9px] font-semibold text-red-300"
          :title="`${session.activeDetached.length} placeholder${session.activeDetached.length === 1 ? '' : 's'} need re-marking`"
        >{{ session.activeDetached.length }} to re-mark</span>
        <button
          class="flex items-center justify-center w-5 h-5 rounded text-gray-600 hover:text-blue-400 hover:bg-gray-700/50 transition-colors"
          title="Download fields.json and sensitive_fields.json"
          @click="downloadPlaceholders"
        >
          <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="currentColor" class="w-3.5 h-3.5">
            <path d="M8 1a.75.75 0 0 1 .75.75v6.19l1.97-1.97a.75.75 0 1 1 1.06 1.06l-3.25 3.25a.75.75 0 0 1-1.06 0L4.22 7.03a.75.75 0 1 1 1.06-1.06L7.25 7.94V1.75A.75.75 0 0 1 8 1ZM2.75 13a.75.75 0 0 0 0 1.5h10.5a.75.75 0 0 0 0-1.5H2.75Z"/>
          </svg>
        </button>
        <button
          v-if="session.viewingParsee"
          type="button"
          class="ml-1 whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] font-medium text-violet-300 bg-violet-500/15 hover:bg-violet-500/30 transition-colors disabled:opacity-50"
          :disabled="autoPlacing"
          title="Delete all ParseeResume placeholders and place mirrors of the RecruiterResume's placeholders (sensitive included) where similar text is found. Approximate; asks first."
          @click="autoPlaceMirrors"
        >{{ autoPlacing ? 'Placing…' : 'Auto-place mirrors' }}</button>
      </div>
      <div class="flex items-center gap-2 shrink-0">
        <label
          v-show="placeholdersOpen"
          class="flex items-center gap-1.5 text-[10px] text-gray-600 cursor-pointer select-none"
          title="Scroll to the newest placeholder when one is added"
        >
          <input
            v-model="autoscroll"
            type="checkbox"
            class="accent-blue-500 w-3 h-3"
          />
          Autoscroll
        </label>
        <button
          type="button"
          aria-controls="placeholders-section"
          :aria-expanded="placeholdersOpen"
          :aria-label="placeholdersOpen ? 'Minimize Placeholders' : 'Maximize Placeholders'"
          :title="placeholdersOpen ? 'Minimize Placeholders' : 'Maximize Placeholders'"
          class="flex size-5 shrink-0 items-center justify-center rounded text-gray-400 hover:bg-gray-800 hover:text-gray-200 cursor-pointer transition-colors focus-visible:ring-2 focus-visible:ring-blue-500"
          @click="placeholdersOpen = !placeholdersOpen"
        >
          <svg aria-hidden="true" class="size-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path :d="placeholdersOpen ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'" />
          </svg>
        </button>
      </div>
    </div>

    <div v-show="placeholdersOpen" id="placeholders-section">
    <!-- placeholders that lost their place when the file was replaced -->
    <div
      v-if="session.activeDetached.length"
      class="mb-2 rounded-lg border border-red-900/60 bg-red-950/30 p-2"
      role="region"
      aria-label="Placeholders to re-mark"
    >
      <p class="text-[11px] font-semibold text-red-300">
        Needs re-marking ({{ session.activeDetached.length }})
      </p>
      <p class="mt-0.5 text-[10px] leading-snug text-red-200/70">
        Their text changed too much in the new file. Select the new text in the document and
        choose <b class="text-red-200">Attach to</b>, or discard ones you no longer need.
        <template v-if="session.activeDetached.some((d) => d.type === 'sensitive')">
          <b class="text-red-200">Runs are blocked</b> until every sensitive one is attached or discarded.
        </template>
      </p>
      <ul class="mt-1.5 max-h-32 space-y-1 overflow-y-auto">
        <li
          v-for="d in session.activeDetached"
          :key="d.key"
          class="flex items-start gap-2 rounded bg-gray-900/60 px-2 py-1"
        >
          <span
            class="mt-1 h-2 w-2 flex-shrink-0 rounded-full"
            :class="d.type === 'tailor' ? 'bg-blue-500' : 'bg-amber-500'"
            :title="d.type"
          />
          <div class="min-w-0 flex-1">
            <p class="truncate font-mono text-xs" :class="d.type === 'tailor' ? 'text-blue-400' : 'text-amber-400'">{{ d.key }}</p>
            <p class="truncate text-[10px] text-gray-500" :title="d.selected_text">was: {{ d.selected_text }}</p>
          </div>
          <button
            type="button"
            class="flex-shrink-0 cursor-pointer rounded px-1 text-xs text-gray-500 hover:text-red-400 disabled:opacity-50"
            :disabled="discarding === d.key"
            :aria-label="`Discard ${d.key}`"
            title="Discard this placeholder"
            @click="discardDetached(d.key, d.type)"
          >✕</button>
        </li>
      </ul>
    </div>

    <p
      v-if="session.viewingParsee && !session.activePlaceholderList.length && !session.activeDetached.length"
      class="text-[11px] text-gray-500 leading-snug"
    >
      No ParseeResume placeholders yet. Mark text by hand, or use
      <b class="text-violet-300">Auto-place mirrors</b> to copy the RecruiterResume's.
    </p>
    <div
      v-if="selectedKeys.length"
      data-ph-selection
      class="mb-1.5 flex flex-wrap items-center gap-2 rounded bg-blue-950/40 px-2 py-1 text-[11px] text-blue-200"
    >
      <span class="font-semibold">{{ selectedKeys.length }} selected</span>
      <span class="text-[10px] text-blue-300/60">drag a handle to move</span>
      <button
        type="button"
        class="ml-auto rounded bg-red-600/20 px-1.5 py-0.5 font-medium text-red-300 hover:bg-red-600/40 disabled:opacity-50"
        :disabled="deleting"
        title="Remove the selected placeholders (Delete key)"
        @click="deleteSelected"
      >Delete</button>
      <button
        type="button"
        class="rounded px-1.5 py-0.5 text-gray-400 hover:text-gray-200"
        title="Clear the selection (Esc)"
        @click="clearSelection"
      >Clear</button>
    </div>
    <ul
      ref="listEl"
      data-ph-selection
      class="space-y-1.5 overflow-y-auto py-1 pr-3"
      :style="{ maxHeight: listMaxHeight + 'px' }"
      @dragover="onListDragOver"
      @dragleave="onListDragLeave"
      @drop="onListDrop"
    >
      <li
        v-for="(ph, idx) in session.activePlaceholderList"
        :key="ph.key"
        :data-ph-key="ph.key"
        :draggable="dragKey === ph.key"
        class="relative flex items-start gap-2 text-sm px-2 py-1.5 rounded transition-colors cursor-pointer"
        :class="[
          selected.has(ph.key) ? 'bg-blue-500/20' : 'bg-gray-800/40',
          {
            'opacity-40': dragKeys.includes(ph.key),
            'ring-1 ring-blue-500/50': selected.has(ph.key),
            'ring-1 ring-red-600/70': session.viewingParsee && session.parseeLinks.mismatched.includes(ph.key),
          },
        ]"
        :aria-selected="selected.has(ph.key)"
        @dragstart="onDragStart(ph.key, $event)"
        @dragend="resetDrag"
        @mousedown="onRowMouseDown"
        @click.capture="onRowSelectClick(ph.key, $event)"
        @click="onRowClick(ph.key, $event)"
      >
        <!-- where the dragged rows would land -->
        <div
          v-if="dropAt === idx"
          class="pointer-events-none absolute inset-x-0 -top-1 h-0.5 rounded-full bg-blue-400"
        />
        <div
          v-else-if="dropAt === idx + 1 && idx === session.activePlaceholderList.length - 1"
          class="pointer-events-none absolute inset-x-0 -bottom-1 h-0.5 rounded-full bg-blue-400"
        />

        <!-- drag handle: the whole left strip of the row -->
        <button
          type="button"
          data-drag-handle
          class="-my-1.5 -ml-2 -mr-1 flex w-7 flex-shrink-0 items-center justify-center self-stretch rounded-l text-gray-600 hover:bg-gray-700/50 hover:text-gray-300 cursor-grab active:cursor-grabbing"
          title="Drag to reorder (Shift-click or Ctrl-click rows to move several)"
          @mousedown="armDrag(ph.key)"
          @mouseup="onHandleMouseUp"
        >
          <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="currentColor" class="w-3 h-3.5">
            <circle cx="5" cy="3" r="1.3" /><circle cx="11" cy="3" r="1.3" />
            <circle cx="5" cy="8" r="1.3" /><circle cx="11" cy="8" r="1.3" />
            <circle cx="5" cy="13" r="1.3" /><circle cx="11" cy="13" r="1.3" />
          </svg>
        </button>

        <!-- type toggle -->
        <button
          class="self-center w-4 h-4 rounded-full flex-shrink-0 flex items-center justify-center transition-colors"
          :class="ph.type === 'tailor' ? 'bg-blue-500/30 hover:bg-amber-500/30' : 'bg-amber-500/30 hover:bg-blue-500/30'"
          :title="RESERVED_SENSITIVE_KEYS.has(ph.key)
            ? 'Reserved key — must stay sensitive'
            : `Switch to ${ph.type === 'tailor' ? 'sensitive' : 'tailor'}`"
          @click="onToggleType(ph.key)"
        >
          <span
            class="w-2 h-2 rounded-full"
            :class="ph.type === 'tailor' ? 'bg-blue-500' : 'bg-amber-500'"
          />
        </button>

        <div class="flex-1 min-w-0">
          <!-- key: normal display or inline rename field -->
          <div v-if="editingKey === ph.key" class="mb-0.5">
            <div class="flex items-center gap-1">
              <input
                :ref="setEditInputEl"
                :value="editValue"
                class="flex-1 min-w-0 font-mono text-xs bg-gray-900 border rounded px-1.5 py-0.5 focus:outline-none focus:ring-1"
                :class="editError
                  ? 'border-red-500 text-red-300 focus:ring-red-500'
                  : 'border-gray-600 text-gray-200 focus:ring-blue-500'"
                @input="onEditInput(($event.target as HTMLInputElement).value)"
                @keydown="onKeydown"
                @blur="cancelRename"
              />
              <!-- Enter-to-confirm hint -->
              <span
                class="flex-shrink-0 flex items-center text-gray-500"
                title="Press Enter to confirm (Esc or click away to cancel)"
              >
                <svg xmlns="http://www.w3.org/2000/svg" class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <polyline points="9 10 4 15 9 20"/>
                  <path d="M20 4v7a4 4 0 0 1-4 4H4"/>
                </svg>
              </span>
            </div>
            <p v-if="editError" class="text-[10px] text-red-400 mt-0.5">{{ editError }}</p>
            <p v-else-if="editValue !== sanitizeKey(editValue)" class="text-[10px] text-gray-500 mt-0.5">
              Will save as: <span class="text-gray-300 font-mono">{{ sanitizeKey(editValue) }}</span>
            </p>
          </div>
          <button
            v-else
            class="font-mono text-xs text-left w-full truncate hover:underline decoration-dotted rounded px-1 -mx-1 py-0.5 bg-white/[0.03] hover:bg-white/[0.06] transition-colors"
            :class="ph.type === 'tailor' ? 'text-blue-400' : 'text-amber-400'"
            title="Click to rename"
            @click="startRename(ph.key)"
          >
            {{ ph.key }}
            <span
              v-if="session.activeReviewKeys.has(ph.key)"
              class="ml-1 inline-block h-1.5 w-1.5 rounded-full bg-amber-400 align-middle"
              title="Its text changed or moved in the replaced file: worth a quick look"
              aria-label="changed by the file replace"
            />
          </button>
          <p v-if="parseeLink(ph.key)" class="mt-0.5 flex flex-wrap items-center gap-1">
            <span
              class="rounded px-1 text-[9px] font-semibold"
              :class="parseeLink(ph.key)!.cls"
              :title="parseeLink(ph.key)!.title"
            >{{ parseeLink(ph.key)!.label }}</span>
            <span
              v-if="session.parseeLinks.textDiffers.has(ph.key)"
              class="rounded bg-amber-500/15 px-1 text-[9px] text-amber-300"
              :title="`Its text here differs from the RecruiterResume's: ${session.placeholders[ph.key]?.selected_text ?? ''}. The RecruiterResume's tailored value replaces it. Rename this key if it should be tailored separately.`"
            >text differs</span>
          </p>

          <!-- selected text preview (value of the highlight; still selectable) -->
          <p class="text-[11px] text-gray-500 truncate mt-0.5 cursor-text">{{ ph.selected_text }}</p>

          <!-- editable value for sensitive (except reserved auto-injected keys) -->
          <p
            v-if="ph.type === 'sensitive' && RESERVED_SENSITIVE_KEYS.has(ph.key)"
            class="mt-1 text-[10px] text-teal-600/80 leading-snug"
          >
            Auto-filled with today's date (your local timezone) when you generate output.
          </p>
          <p
            v-else-if="mirroredSensitive(ph.key, ph.type)"
            class="mt-1 text-[10px] text-teal-600/80 leading-snug"
          >
            Filled with the RecruiterResume's value for {{ ph.key }}.
          </p>
          <input
            v-else-if="ph.type === 'sensitive'"
            :value="ph.value ?? ph.selected_text"
            placeholder="Enter real value…"
            class="mt-1 w-full text-xs bg-gray-800 border border-gray-700 rounded px-2 py-1 text-amber-300 placeholder-gray-600 focus:outline-none focus:ring-1 focus:ring-amber-500"
            @input="
              (e) =>
                session.updatePlaceholderValue(
                  ph.key,
                  (e.target as HTMLInputElement).value,
                )
            "
          />
        </div>

        <!-- remove -->
        <button
          class="text-gray-600 hover:text-red-400 text-xs flex-shrink-0 transition-colors"
          title="Remove placeholder"
          @click="onRemoveClick(ph.key)"
        >
          ✕
        </button>
      </li>
    </ul>
    <!-- drag to make the list taller (never shorter than its default) -->
    <div
      class="group mt-1 flex h-2.5 cursor-ns-resize items-center justify-center"
      title="Drag to resize the list (double-click to reset)"
      @mousedown="startListDrag"
      @dblclick="listMaxHeight = LIST_MIN_HEIGHT"
    >
      <div class="h-1 w-10 rounded-full bg-gray-700 transition-colors group-hover:bg-blue-500/70" />
    </div>
    </div>
  </div>
</template>
