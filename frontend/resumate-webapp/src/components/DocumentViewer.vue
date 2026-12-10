<script setup lang="ts">
import { ref, watch, nextTick, computed, onMounted, onUnmounted } from 'vue'
import { useSessionStore } from '../stores/session'
import { usePipelineStore } from '../stores/pipeline'
import { sanitizeKey } from '../stores/session'
import type { DocKind, JinjaHazard, PlaceholderResponse } from '../api/client'
import { showFlash } from '../utils/flash'
import { parseApiError } from '../utils/apiError'
import ReplaceReportBanner from './ReplaceReportBanner.vue'

const session = useSessionStore()
const pipeline = usePipelineStore()

/* ── document tabs (resume / ParseeResume / cover letter) ─────────── */
const docTabs = computed(() => {
  const tabs: { doc: DocKind; label: string; title: string }[] = []
  if (session.isParseeSession) {
    tabs.push(
      { doc: 'resume', label: 'Recruiter', title: 'RecruiterResume: the copy a recruiter reads (tailored and page-fitted)' },
      { doc: 'parsee', label: 'Parsee', title: 'ParseeResume: the copy the ATS parses (mirrors the RecruiterResume by key name)' },
    )
  } else {
    tabs.push({ doc: 'resume', label: 'Resume', title: 'Resume' })
  }
  if (session.hasCoverLetterUpload) tabs.push({ doc: 'cover_letter', label: 'Cover Letter', title: 'Cover letter' })
  return tabs
})

/* ── replace the ParseeResume file, keeping placeholders ────────────── */
const parseeReplaceInput = ref<HTMLInputElement | null>(null)
const replacingParsee = ref(false)

async function onReplaceParsee(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || replacingParsee.value) return
  replacingParsee.value = true
  try {
    const report = await session.replaceFile('parsee', file)
    if (report) {
      const left = report.counts.detached
      showFlash(
        left
          ? `ParseeResume replaced. ${left} placeholder${left === 1 ? '' : 's'} need${left === 1 ? 's' : ''} re-marking.`
          : 'ParseeResume replaced. All placeholders carried over.',
        left ? 'warning' : 'info',
      )
    }
  } catch (err: unknown) {
    showFlash(`Replace failed: ${parseApiError(err).message}`, 'error')
  } finally {
    replacingParsee.value = false
  }
}

/** How-to-use right pane: default expanded; slides off to the right when minimized. */
// KNOB ui.how_to_use.open: How-to-use panel expanded on first load
const howToUseOpen = ref(true)

watch(() => session.hasSession, (has, prev) => {
  // Home / reset → restore the initial expanded help pane
  if (!has && prev) howToUseOpen.value = true
})

const viewerEl = ref<HTMLDivElement | null>(null)
const contentEl = ref<HTMLDivElement | null>(null)
const popoverEl = ref<HTMLDivElement | null>(null)
const nameInputEl = ref<HTMLInputElement | null>(null)
const popover = ref<{
  x: number
  y: number
  text: string
  startOffset: number
  endOffset: number
  /** Set after user picks a type when Quick label is enabled */
  pendingType?: 'tailor' | 'sensitive'
} | null>(null)

/* ── hover tooltip over an existing placeholder ─────────────────── */
const hoverTip = ref<{ x: number; y: number; type: 'tailor' | 'sensitive'; key: string } | null>(null)

/* ── right-click context menu over an existing placeholder ──────── */
const ctxMenuEl = ref<HTMLDivElement | null>(null)
const ctxMenu = ref<{ x: number; y: number; type: 'tailor' | 'sensitive'; key: string } | null>(null)

/* ── resize handles shown on hover over an existing placeholder ─── */
type HandlePoint = { x: number; y: number; h: number }
const resizeHandles = ref<{
  key: string
  type: 'tailor' | 'sensitive'
  start: HandlePoint
  end: HandlePoint
} | null>(null)
const dragging = ref(false)
/** Live draft of the dragged placeholder's range; overrides the highlight. */
const dragDraft = ref<{ key: string; start: number; end: number } | null>(null)
/** Mutable per-drag bookkeeping (not reactive). */
let dragState: {
  key: string
  which: 'start' | 'end'
  origStart: number
  origEnd: number
} | null = null
/** Suppress click/selection side-effects briefly after a drag ends. */
let suppressInteractionUntil = 0

/** "header", "header and footer", "header, footer and text box". */
const hiddenPartsLabel = computed(() => {
  const parts = session.activeHiddenTextParts
  if (parts.length <= 1) return parts[0] ?? ''
  return `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`
})

// KNOB-MIRROR ui.highlight.colors: resize-handle colors repeat the highlight colors
const handleColor = computed(() =>
  resizeHandles.value?.type === 'sensitive' ? 'rgb(245, 158, 11)' : 'rgb(59, 130, 246)',
)

function handleStyle(side: 'start' | 'end'): Record<string, string> {
  const rh = resizeHandles.value
  if (!rh) return {}
  const p = rh[side]
  return {
    left: p.x + 'px',
    top: p.y + 'px',
    height: p.h + 'px',
    '--handle-color': handleColor.value,
    pointerEvents: dragging.value ? 'none' : 'auto',
  }
}

/** The name being typed in the quick-label input */
const quickLabelName = ref('')

/** True when the sanitized typed name already belongs to another placeholder */
const quickLabelDuplicate = computed(() => {
  const raw = quickLabelName.value.trim()
  if (!raw) return false
  return sanitizeKey(raw) in session.activePlaceholders
})

/* ── ephemeral toasts ────────────────────────────────────────────── */
const toast = ref<{ text: string; kind: 'error' | 'warning' } | null>(null)
let toastTimer: ReturnType<typeof setTimeout> | null = null
// KNOB-MIRROR ui.toast.durations: in-viewer toast default duration
function showToast(message: string, kind: 'error' | 'warning' = 'error', ms = 5500) {
  toast.value = { text: message, kind }
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { toast.value = null }, ms)
}

/* ── dismiss popover on outside click ───────────────────────────── */

function onDocumentMouseDown(e: MouseEvent) {
  const target = e.target as HTMLElement

  // Dismiss the right-click menu on any click outside it.
  if (ctxMenu.value && !ctxMenuEl.value?.contains(target)) {
    ctxMenu.value = null
  }

  if (!popover.value) return
  if (popoverEl.value?.contains(target)) return

  // In naming phase, clicking outside creates with auto-name (or typed name if any).
  // If the typed name is a duplicate, discard the placeholder entirely.
  if (popover.value.pendingType) {
    if (quickLabelDuplicate.value) {
      closePopover()
      return
    }
    doCreatePlaceholder(
      popover.value.pendingType,
      quickLabelName.value.trim() ? sanitizeKey(quickLabelName.value) : undefined,
    )
    return
  }

  closePopover()
}

function onDocumentKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape' && ctxMenu.value) {
    ctxMenu.value = null
    return
  }
  if (!popover.value) return
  // Phase 1: Enter defaults to 'tailor'
  if (e.key === 'Enter' && !popover.value.pendingType) {
    e.preventDefault()
    markAs('tailor')
  }
}

onMounted(() => {
  document.addEventListener('mousedown', onDocumentMouseDown)
  document.addEventListener('keydown', onDocumentKeyDown)
})
onUnmounted(() => {
  document.removeEventListener('mousedown', onDocumentMouseDown)
  document.removeEventListener('keydown', onDocumentKeyDown)
  document.removeEventListener('mousemove', onDragMove)
  document.removeEventListener('mouseup', onDragEnd)
  document.body.style.cursor = ''
  document.body.style.userSelect = ''
})

/* ── selection → offset mapping ─────────────────────────────────── */

function findOffsetAncestor(node: Node): HTMLElement | null {
  let el: HTMLElement | null = node instanceof HTMLElement ? node : node.parentElement
  while (el && el !== viewerEl.value) {
    if (el.hasAttribute('data-offset')) return el
    el = el.parentElement
  }
  return null
}

/**
 * Compute the character offset within `element` that corresponds to a DOM
 * (node, offset) pair, treating <br> as a single "\n" character.
 *
 * Range.toString() does NOT include line breaks for <br>, but our raw_text
 * does (one "\n" per soft line break inside a paragraph). So we cannot use
 * Range.toString().length here — it would be off by 1 per <br> traversed.
 */
function charOffsetInElement(element: HTMLElement, targetNode: Node, targetOffset: number): number {
  // Length contribution of an entire subtree (text + <br>=1).
  function subtreeLength(node: Node): number {
    if (node.nodeType === Node.TEXT_NODE) return (node.textContent || '').length
    if (node.nodeName === 'BR') return 1
    let total = 0
    for (let i = 0; i < node.childNodes.length; i++) {
      total += subtreeLength(node.childNodes[i])
    }
    return total
  }

  let count = 0
  let done = false

  function walk(node: Node): void {
    if (done) return

    if (node === targetNode) {
      if (node.nodeType === Node.TEXT_NODE) {
        count += targetOffset
      } else {
        // Element node: targetOffset is the index of its child boundaries.
        for (let i = 0; i < targetOffset; i++) {
          count += subtreeLength(node.childNodes[i])
        }
      }
      done = true
      return
    }

    if (node.nodeType === Node.TEXT_NODE) {
      count += (node.textContent || '').length
      return
    }
    if (node.nodeName === 'BR') {
      count += 1
      return
    }

    for (let i = 0; i < node.childNodes.length; i++) {
      walk(node.childNodes[i])
      if (done) return
    }
  }

  walk(element)
  return count
}

function getSelectionInfo(): { text: string; start: number; end: number } | null {
  const sel = window.getSelection()
  if (!sel || sel.isCollapsed || !sel.rangeCount) return null

  const range = sel.getRangeAt(0)
  if (!sel.toString().trim()) return null

  const startEl = findOffsetAncestor(range.startContainer)
  const endEl = findOffsetAncestor(range.endContainer)
  if (!startEl || !endEl) return null

  const startElOffset = parseInt(startEl.dataset.offset!, 10)
  const endElOffset = parseInt(endEl.dataset.offset!, 10)

  const startLocal = charOffsetInElement(startEl, range.startContainer, range.startOffset)
  const endLocal = charOffsetInElement(endEl, range.endContainer, range.endOffset)

  const start = startElOffset + startLocal
  const end = endElOffset + endLocal
  if (end <= start) return null

  // Derive text from raw_text so it always matches the offsets exactly
  // (incl. \t and \n characters, which DOM Selection may normalise).
  const text = session.activeRawText.slice(start, end)
  if (!text) return null

  return { text, start, end }
}

/* ── popover on text selection ──────────────────────────────────── */

function onMouseUp() {
  if (dragging.value || Date.now() < suppressInteractionUntil) return
  setTimeout(async () => {
    const info = getSelectionInfo()
    if (!info || !viewerEl.value) {
      return
    }

    // If the selection overlaps an already-marked placeholder, do nothing:
    // re-marking it would 409, and clearing now lives in the right-click menu.
    const overlaps = Object.values(session.activePlaceholders).some(
      (ph) => ph.start_offset < info.end && ph.end_offset > info.start,
    )
    if (overlaps) {
      window.getSelection()?.removeAllRanges()
      return
    }

    const sel = window.getSelection()
    if (!sel || !sel.rangeCount) return
    const range = sel.getRangeAt(0)
    const rects = range.getClientRects()
    if (!rects.length) return

    const last = rects[rects.length - 1]
    const container = viewerEl.value.getBoundingClientRect()

    popover.value = {
      x: last.right - container.left,
      y: last.bottom - container.top + viewerEl.value.scrollTop + 4,
      text: info.text,
      startOffset: info.start,
      endOffset: info.end,
    }

    // After the popover renders, ensure it is fully visible inside the scroll container.
    await nextTick()
    if (popoverEl.value && viewerEl.value) {
      const popRect = popoverEl.value.getBoundingClientRect()
      const viewRect = viewerEl.value.getBoundingClientRect()
      if (popRect.bottom > viewRect.bottom) {
        viewerEl.value.scrollTop += popRect.bottom - viewRect.bottom + 8
      }
    }
  }, 10)
}

function closePopover() {
  popover.value = null
  window.getSelection()?.removeAllRanges()
}

/* ── hover / right-click on existing placeholder spans ──────────── */

function findPhSpan(target: EventTarget | null): HTMLElement | null {
  const el = target as HTMLElement | null
  if (!el || typeof el.closest !== 'function') return null
  return el.closest<HTMLElement>(
    '.placeholder-tailor-inline, .placeholder-sensitive-inline',
  )
}

function phInfoFromSpan(
  span: HTMLElement,
): { key: string; type: 'tailor' | 'sensitive' } | null {
  const key = span.dataset.phKey
  if (!key) return null
  const ph = session.activePlaceholders[key]
  const type: 'tailor' | 'sensitive' =
    (ph?.type as 'tailor' | 'sensitive') ??
    (span.classList.contains('placeholder-sensitive-inline') ? 'sensitive' : 'tailor')
  return { key, type }
}

function isHandleTarget(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null
  return !!(el && typeof el.closest === 'function' && el.closest('.ph-resize-handle'))
}

function onViewerMouseOver(e: MouseEvent) {
  if (ctxMenu.value || dragging.value) return

  const span = findPhSpan(e.target)
  if (span && viewerEl.value) {
    const info = phInfoFromSpan(span)
    if (!info) return
    const r = span.getBoundingClientRect()
    const c = viewerEl.value.getBoundingClientRect()
    hoverTip.value = {
      x: r.left - c.left + viewerEl.value.scrollLeft + r.width / 2,
      y: r.top - c.top + viewerEl.value.scrollTop,
      type: info.type,
      key: info.key,
    }
    showHandlesFor(info.key, info.type)
    return
  }

  // Keep handles/tooltip alive while hovering a handle itself.
  if (isHandleTarget(e.target)) return

  hoverTip.value = null
  resizeHandles.value = null
}

function onViewerMouseLeave() {
  if (dragging.value) return
  hoverTip.value = null
  resizeHandles.value = null
}

/* ── resize handle positioning ──────────────────────────────────── */

function cssEscapeKey(key: string): string {
  const fn = (window as unknown as { CSS?: { escape?: (s: string) => string } }).CSS?.escape
  return fn ? fn(key) : key
}

/** Span edges → handle points in the viewer's scroll-content coordinates. */
function computeHandlePoints(key: string): { start: HandlePoint; end: HandlePoint } | null {
  if (!contentEl.value || !viewerEl.value) return null
  const spans = contentEl.value.querySelectorAll<HTMLElement>(
    `[data-ph-key="${cssEscapeKey(key)}"]`,
  )
  if (!spans.length) return null
  const rects: DOMRect[] = []
  spans.forEach((s) => {
    for (const r of Array.from(s.getClientRects())) rects.push(r as DOMRect)
  })
  if (!rects.length) return null
  const first = rects[0]
  const last = rects[rects.length - 1]
  const v = viewerEl.value.getBoundingClientRect()
  const sl = viewerEl.value.scrollLeft
  const st = viewerEl.value.scrollTop
  return {
    start: { x: first.left - v.left + sl, y: first.top - v.top + st, h: first.height },
    end: { x: last.right - v.left + sl, y: last.top - v.top + st, h: last.height },
  }
}

function showHandlesFor(key: string, type: 'tailor' | 'sensitive') {
  const pts = computeHandlePoints(key)
  resizeHandles.value = pts ? { key, type, start: pts.start, end: pts.end } : null
}

function refreshHandles(key: string) {
  const ph = session.activePlaceholders[key]
  if (!ph) {
    resizeHandles.value = null
    return
  }
  showHandlesFor(key, ph.type as 'tailor' | 'sensitive')
}

/* ── caret-from-point helpers (cross-browser) ───────────────────── */

function caretRangeFromPoint(x: number, y: number): Range | null {
  const d = document as Document & {
    caretRangeFromPoint?: (x: number, y: number) => Range | null
    caretPositionFromPoint?: (
      x: number,
      y: number,
    ) => { offsetNode: Node; offset: number } | null
  }
  if (d.caretRangeFromPoint) return d.caretRangeFromPoint(x, y)
  if (d.caretPositionFromPoint) {
    const p = d.caretPositionFromPoint(x, y)
    if (!p) return null
    const r = document.createRange()
    r.setStart(p.offsetNode, p.offset)
    r.collapse(true)
    return r
  }
  return null
}

/** Map a viewport point to a raw_text offset, or null if off-text. */
function offsetFromPoint(x: number, y: number): number | null {
  const range = caretRangeFromPoint(x, y)
  if (!range) return null
  const el = findOffsetAncestor(range.startContainer)
  if (!el) return null
  const base = parseInt(el.dataset.offset!, 10)
  return base + charOffsetInElement(el, range.startContainer, range.startOffset)
}

/** Caret rect for the dragged handle, so it visually follows the cursor. */
function caretPointAt(x: number, y: number): HandlePoint | null {
  if (!viewerEl.value) return null
  const range = caretRangeFromPoint(x, y)
  if (!range) return null
  const rects = range.getClientRects()
  let r: DOMRect | null = rects.length ? (rects[0] as DOMRect) : (range.getBoundingClientRect() as DOMRect)
  if (!r || (r.height === 0 && r.width === 0)) {
    const node = range.startContainer
    const host = node.nodeType === Node.TEXT_NODE ? node.parentElement : (node as HTMLElement)
    if (!host) return null
    const hr = host.getBoundingClientRect()
    r = new DOMRect(x, hr.top, 0, hr.height)
  }
  const v = viewerEl.value.getBoundingClientRect()
  return {
    x: r.left - v.left + viewerEl.value.scrollLeft,
    y: r.top - v.top + viewerEl.value.scrollTop,
    h: r.height || 18,
  }
}

/* ── handle drag lifecycle ──────────────────────────────────────── */

function onHandleMouseDown(which: 'start' | 'end', e: MouseEvent) {
  if (e.button !== 0) return
  e.preventDefault()
  e.stopPropagation()
  const rh = resizeHandles.value
  if (!rh) return
  const ph = session.activePlaceholders[rh.key]
  if (!ph) return

  dragState = {
    key: rh.key,
    which,
    origStart: ph.start_offset,
    origEnd: ph.end_offset,
  }
  dragDraft.value = { key: rh.key, start: ph.start_offset, end: ph.end_offset }
  dragging.value = true
  hoverTip.value = null
  ctxMenu.value = null
  popover.value = null

  document.body.style.cursor = 'ew-resize'
  document.body.style.userSelect = 'none'
  document.addEventListener('mousemove', onDragMove)
  document.addEventListener('mouseup', onDragEnd)
}

function onDragMove(e: MouseEvent) {
  if (!dragState || !dragDraft.value) return
  e.preventDefault()
  window.getSelection()?.removeAllRanges()

  const off = offsetFromPoint(e.clientX, e.clientY)
  if (off != null) {
    let { start, end } = dragDraft.value
    if (dragState.which === 'start') {
      // Can't cross the (fixed) end handle; keep ≥ 1 char. Overlap with
      // OTHER placeholders is allowed here — it 409s on drop.
      start = Math.max(0, Math.min(off, end - 1))
    } else {
      end = Math.min(session.activeRawText.length, Math.max(off, start + 1))
    }
    if (start !== dragDraft.value.start || end !== dragDraft.value.end) {
      dragDraft.value = { key: dragState.key, start, end }
      applyHighlights()
    }
  }

  // Reposition handles: the dragged one tracks the cursor caret; the other
  // sits on the (re-rendered) span edge.
  const pts = computeHandlePoints(dragState.key)
  const dragged = caretPointAt(e.clientX, e.clientY)
  if (resizeHandles.value && pts) {
    resizeHandles.value = {
      ...resizeHandles.value,
      start: dragState.which === 'start' ? dragged ?? pts.start : pts.start,
      end: dragState.which === 'end' ? dragged ?? pts.end : pts.end,
    }
  }
}

async function onDragEnd() {
  document.removeEventListener('mousemove', onDragMove)
  document.removeEventListener('mouseup', onDragEnd)
  document.body.style.cursor = ''
  document.body.style.userSelect = ''

  const ds = dragState
  const draft = dragDraft.value
  dragState = null
  dragging.value = false
  suppressInteractionUntil = Date.now() + 120

  if (!ds || !draft) {
    dragDraft.value = null
    applyHighlights()
    return
  }

  // No effective change → just settle the handles back on the edges.
  if (draft.start === ds.origStart && draft.end === ds.origEnd) {
    dragDraft.value = null
    applyHighlights()
    refreshHandles(ds.key)
    return
  }

  try {
    await session.resizePlaceholder(ds.key, draft.start, draft.end)
    dragDraft.value = null
    await nextTick()
    applyHighlights()
    refreshHandles(ds.key)
  } catch (err) {
    // Revert the preview, flash the placeholder red, and explain.
    dragDraft.value = null
    applyHighlights()
    flashError(ds.key)
    refreshHandles(ds.key)
    const raw = err instanceof Error ? err.message : String(err)
    if (/^409/.test(raw) || /overlap/i.test(raw)) {
      showToast('That edge would overlap another placeholder — resize reverted.', 'error', 4500)
    } else {
      showToast(`Couldn't resize placeholder: ${raw}`, 'error')
    }
  }
}

function flashError(key: string) {
  if (!contentEl.value) return
  const spans = contentEl.value.querySelectorAll<HTMLElement>(
    `[data-ph-key="${cssEscapeKey(key)}"]`,
  )
  spans.forEach((s) => {
    s.classList.add('ph-flash-error')
    setTimeout(() => s.classList.remove('ph-flash-error'), 700)
  })
}

function flashLocate(key: string) {
  if (!contentEl.value) return
  const spans = contentEl.value.querySelectorAll<HTMLElement>(
    `[data-ph-key="${cssEscapeKey(key)}"]`,
  )
  spans.forEach((s) => {
    s.classList.add('ph-flash-locate')
    setTimeout(() => s.classList.remove('ph-flash-locate'), 900)
  })
}

function onViewerClick(e: MouseEvent) {
  // Left-click on an existing highlight: ask the placeholder list to scroll
  // the associated box into view. Ignore clicks that are part of a text
  // selection (handled by onMouseUp).
  if (e.button !== 0) return
  if (dragging.value || Date.now() < suppressInteractionUntil) return
  if (isHandleTarget(e.target)) return
  const sel = window.getSelection()
  if (sel && !sel.isCollapsed) return
  const span = findPhSpan(e.target)
  if (!span) return
  const key = span.dataset.phKey
  if (key) session.requestScrollToPlaceholder(key)
}

function onViewerContextMenu(e: MouseEvent) {
  const span = findPhSpan(e.target)
  if (!span || !viewerEl.value) return // allow the native menu elsewhere
  e.preventDefault()
  const info = phInfoFromSpan(span)
  if (!info) return
  hoverTip.value = null
  const c = viewerEl.value.getBoundingClientRect()
  ctxMenu.value = {
    x: e.clientX - c.left + viewerEl.value.scrollLeft,
    y: e.clientY - c.top + viewerEl.value.scrollTop,
    type: info.type,
    key: info.key,
  }
}

async function deletePlaceholderFromMenu() {
  const key = ctxMenu.value?.key
  ctxMenu.value = null
  if (!key) return
  await session.removePlaceholder(key)
}

async function markAs(type: 'tailor' | 'sensitive') {
  if (!popover.value) return

  if (pipeline.quickLabel) {
    // Enter naming phase: show text input inside the popover
    popover.value = { ...popover.value, pendingType: type }
    quickLabelName.value = ''
    await nextTick()
    nameInputEl.value?.focus()
    return
  }

  await doCreatePlaceholder(type, undefined)
}

/** Give a placeholder left detached by a file replace this selection. */
async function attachDetached(key: string) {
  if (!popover.value || !key) return
  const { text, startOffset, endOffset } = popover.value
  try {
    const result = await session.reattachPlaceholder(key, text, startOffset, endOffset)
    closePopover()
    showFlash(`Attached ${key} to the selected text.`, 'info')
    if (result?.warning) showToast(result.warning, 'warning', 8000)
  } catch (e) {
    showToast(`Couldn't attach ${key}: ${parseApiError(e).message}`, 'error')
    closePopover()
  }
}

async function confirmQuickLabel() {
  if (!popover.value?.pendingType) return
  if (quickLabelDuplicate.value) return   // block enter on duplicate
  const raw = quickLabelName.value.trim()
  const customKey = raw ? sanitizeKey(raw) : undefined
  await doCreatePlaceholder(popover.value.pendingType, customKey || undefined)
}

async function doCreatePlaceholder(type: 'tailor' | 'sensitive', customKey?: string) {
  if (!popover.value) return
  try {
    const result = await session.addPlaceholder(
      popover.value.text,
      popover.value.startOffset,
      popover.value.endOffset,
      type,
      customKey,
    )
    closePopover()
    if (result?.warning) {
      showToast(result.warning, 'warning', 8000)
    }
    if (result?.reserved_note) {
      showFlash(result.reserved_note, 'info')
    }
  } catch (e) {
    console.error('Failed to add placeholder:', e)
    const raw = e instanceof Error ? e.message : String(e)
    const friendly =
      /400/.test(raw)
        ? "This selection couldn't be mapped back to the document — likely a tab, soft line break, or other formatting edge case we don't yet support. Try selecting a slightly different region. (We're working on covering more cases.)"
        : `Couldn't add placeholder: ${raw}`
    showToast(friendly, 'error')
    closePopover()
  }
}

/* ── highlight injection ────────────────────────────────────────── */

function escapeHtml(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function textToInnerHtml(s: string): string {
  let h = escapeHtml(s)
  h = h.replace(/\t/g, '<span class="docx-tab">\t</span>')
  h = h.replace(/\n/g, '<br>')
  return h
}

/** Flat highlight segment: a placeholder span or a Jinja-hazard span.
 * Both only *wrap* text — the in-element character stream stays byte-equal
 * to raw_text, which the offset mapping depends on. */
type HighlightSegment = {
  start: number
  end: number
  kind: 'ph' | 'hazard'
  ph?: PlaceholderResponse
}

function buildHighlightedContent(
  elementText: string,
  elementOffset: number,
  phs: PlaceholderResponse[],
  hazards: JinjaHazard[],
): string {
  const elEnd = elementOffset + elementText.length
  const segments: HighlightSegment[] = [
    ...phs.map((ph) => ({
      start: ph.start_offset,
      end: ph.end_offset,
      kind: 'ph' as const,
      ph,
    })),
    ...hazards.map((h) => ({ start: h.start, end: h.end, kind: 'hazard' as const })),
  ]
    .filter((s) => s.start < elEnd && s.end > elementOffset)
    // On a start tie, placeholders win so they keep their full span.
    .sort((a, b) => a.start - b.start || (a.kind === 'ph' ? -1 : 1))

  if (!segments.length) return textToInnerHtml(elementText) || '&nbsp;'

  let result = ''
  let pos = 0

  for (const seg of segments) {
    // Clamp to `pos` so a (transient, drag-preview) overlap with an
    // earlier segment never duplicates characters — the earlier one
    // already consumed the shared region.
    const localStart = Math.max(pos, Math.max(0, seg.start - elementOffset))
    const localEnd = Math.min(elementText.length, seg.end - elementOffset)
    if (localEnd <= localStart) continue

    if (localStart > pos) {
      result += textToInnerHtml(elementText.slice(pos, localStart))
    }

    if (seg.kind === 'ph' && seg.ph) {
      const cls =
        seg.ph.type === 'tailor' ? 'placeholder-tailor-inline' : 'placeholder-sensitive-inline'
      result += `<span class="${cls}" data-ph-key="${escapeHtml(seg.ph.key)}">`
    } else {
      result +=
        '<span class="jinja-hazard-inline" title="Template marker — conflicts with the internal template engine; tailoring is disabled">'
    }
    result += textToInnerHtml(elementText.slice(localStart, localEnd))
    result += '</span>'

    pos = localEnd
  }

  if (pos < elementText.length) {
    result += textToInnerHtml(elementText.slice(pos))
  }

  return result || '&nbsp;'
}

/**
 * Placeholder list with the in-progress resize draft applied, so the
 * highlight previews live as a handle is dragged.
 */
function currentPhList(): PlaceholderResponse[] {
  const list = Object.values(session.activePlaceholders)
  const d = dragDraft.value
  if (!d) return list
  return list.map((p) =>
    p.key === d.key ? { ...p, start_offset: d.start, end_offset: d.end } : p,
  )
}

function applyHighlights() {
  if (!contentEl.value) return
  const els = contentEl.value.querySelectorAll<HTMLElement>('[data-offset]')
  const phList = currentPhList()

  els.forEach((el) => {
    const elOffset = parseInt(el.dataset.offset!, 10)
    const elemId = el.dataset.elementId
    const structElem = session.activeStructure.find((e) => e.id === elemId)
    if (!structElem) return

    el.innerHTML = buildHighlightedContent(
      structElem.text,
      elOffset,
      phList,
      session.activeJinjaHazards,
    )
  })
}

watch(
  () => [session.activeRenderedHtml, session.activePlaceholders],
  async () => {
    await nextTick()
    applyHighlights()
  },
  { deep: true },
)

/* Switching between resume ⇄ cover letter: drop any transient UI state
 * anchored to the previous document's DOM. */
watch(
  () => session.activeDoc,
  () => {
    popover.value = null
    ctxMenu.value = null
    hoverTip.value = null
    resizeHandles.value = null
    dragDraft.value = null
    window.getSelection()?.removeAllRanges()
  },
)

/**
 * Smooth-scroll the viewer to `targetTop`, then invoke `done` *after* the
 * scroll settles. There's no reliable cross-browser "smooth scroll finished"
 * promise, so we poll: complete once we reach the (clamped) target or motion
 * stalls — with a hard timeout safety net.
 */
function scrollViewerThen(targetTop: number, done: () => void) {
  const el = viewerEl.value
  if (!el) return
  const max = el.scrollHeight - el.clientHeight
  const target = Math.max(0, Math.min(targetTop, max))
  if (Math.abs(el.scrollTop - target) < 2) {
    done()
    return
  }
  el.scrollTo({ top: target, behavior: 'smooth' })
  const startTop = el.scrollTop
  let last = startTop
  let moved = false
  let stable = 0
  let elapsed = 0
  const step = () => {
    const cur = viewerEl.value?.scrollTop
    if (cur == null) return
    elapsed += 16
    if (Math.abs(cur - startTop) > 1) moved = true
    if (Math.abs(cur - target) <= 2) {
      done()
      return
    }
    stable = moved && Math.abs(cur - last) < 0.5 ? stable + 1 : 0
    last = cur
    if (stable >= 3 || elapsed > 1500) {
      done()
      return
    }
    requestAnimationFrame(step)
  }
  requestAnimationFrame(step)
}

/* Reciprocal of the placeholder-list scroll: a click on a placeholder row
 * scrolls this viewer so the matching highlight is centered, then (once the
 * scroll has settled) briefly pulses it. */
watch(
  () => session.scrollToHighlight,
  async (req) => {
    if (!req || !viewerEl.value || !contentEl.value) return
    await nextTick()
    const span = contentEl.value.querySelector<HTMLElement>(
      `[data-ph-key="${cssEscapeKey(req.key)}"]`,
    )
    if (!span) return
    const v = viewerEl.value.getBoundingClientRect()
    const r = span.getBoundingClientRect()
    const targetTop =
      viewerEl.value.scrollTop + (r.top - v.top) - (viewerEl.value.clientHeight / 2 - r.height / 2)
    scrollViewerThen(targetTop, () => flashLocate(req.key))
  },
)

</script>

<template>
  <div class="relative flex h-full bg-gray-900">
    <!-- left column: document switcher on top, the scrolling document below.
         The switcher sits OUTSIDE the scroll container so the scrollbar starts
         at its bottom edge instead of running up to the navbar. -->
    <div class="flex min-w-0 flex-1 flex-col">
    <!-- document bar: document tabs (Resume / Recruiter + Parsee in a Parsee
         session, Cover Letter once uploaded), the file name, Replace for the
         ParseeResume, and the Help button when the pane is minimized -->
    <div
      v-if="session.hasSession"
      class="z-40 flex flex-shrink-0 items-center gap-1 px-4 pt-2 pb-1.5 bg-gray-900/95 backdrop-blur border-b border-gray-800"
    >
      <template v-if="docTabs.length > 1">
        <button
          v-for="tab in docTabs"
          :key="tab.doc"
          class="text-[11px] font-semibold uppercase tracking-wider px-2.5 py-1 rounded transition-colors"
          :class="session.activeDoc === tab.doc
            ? 'bg-gray-700 text-gray-200'
            : 'text-gray-500 hover:text-gray-300'"
          :title="tab.title"
          @click="session.activeDoc = tab.doc"
        >
          {{ tab.label }}
        </button>
      </template>
      <!-- py-1 matches the tab buttons so the bar keeps one height either way -->
      <span
        class="min-w-0 truncate py-1 text-[10px] text-gray-600"
        :class="docTabs.length > 1 ? 'ml-2' : ''"
      >
        {{ session.activeFilename }}
      </span>
      <template v-if="session.viewingParsee">
        <button
          type="button"
          class="ml-1 flex-shrink-0 cursor-pointer rounded px-1.5 py-0.5 text-[10px] text-gray-400 hover:bg-gray-800 hover:text-gray-200 disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="pipeline.isRunning || replacingParsee"
          :title="pipeline.isRunning
            ? 'Wait for the run to finish'
            : 'Swap in an edited copy of the ParseeResume (.docx); placeholders carry over where the text still matches'"
          @click="parseeReplaceInput?.click()"
        >{{ replacingParsee ? 'Replacing…' : 'Replace file…' }}</button>
        <input
          ref="parseeReplaceInput"
          type="file"
          class="hidden"
          accept=".docx"
          @change="onReplaceParsee"
        />
      </template>
      <!-- expand the minimized help pane; lives here (not floating over the
           document) so it never covers the document's scrollbar -->
      <button
        v-if="!howToUseOpen"
        type="button"
        class="ml-auto flex flex-shrink-0 items-center gap-1 rounded px-2 py-1 text-[11px] font-semibold uppercase tracking-wider text-gray-500 transition-colors hover:bg-gray-800 hover:text-gray-300"
        title="Show how to use"
        aria-label="Show how to use panel"
        @click="howToUseOpen = true"
      >
        <svg xmlns="http://www.w3.org/2000/svg" class="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <polyline points="15 18 9 12 15 6" />
        </svg>
        Help
      </button>
    </div>

    <!-- rendered resume — independent vertical scroll -->
    <div
      class="relative min-h-0 min-w-0 flex-1 overflow-auto"
      ref="viewerEl"
      @mouseup="onMouseUp"
      @click="onViewerClick"
      @mouseover="onViewerMouseOver"
      @mouseleave="onViewerMouseLeave"
      @contextmenu="onViewerContextMenu"
    >

    <!-- Jinja-hazard warning banner (sticky so it stays visible while scrolling) -->
    <div
      v-if="session.hasSession && session.activeHasJinjaHazards"
      class="sticky top-0 z-40 mx-4 mt-3 rounded-lg border border-red-800/70 bg-red-950/95 backdrop-blur px-4 py-2.5 shadow-lg flex items-start gap-2.5"
      role="alert"
    >
      <span
        class="flex-shrink-0 w-4 h-4 mt-0.5 rounded-full border border-red-400/60 text-red-300 flex items-center justify-center text-[9px] font-semibold font-sans"
        aria-hidden="true"
      >!</span>
      <div class="text-[11px] leading-relaxed text-red-200">
        <p>
          <b class="text-red-300">This document contains template markers</b>
          (<code v-pre class="font-mono text-red-300">{{ }}</code>,
          <code v-pre class="font-mono text-red-300">{% %}</code>,
          <code v-pre class="font-mono text-red-300">{# #}</code> — or their .tex
          equivalents), <b class="text-red-300">highlighted in red</b> below.
          They conflict with the internal template engine, so
          <b class="text-red-300">{{ session.viewingCoverLetter ? 'Generate Cover Letter' : 'Tailor Resume' }} is disabled</b>
          for this document. Remove the markers from the source file and re-upload.
        </p>
        <p v-if="session.activeHiddenHazardCount > 0" class="mt-1 text-red-300/90">
          {{ session.activeHiddenHazardCount }} additional marker{{ session.activeHiddenHazardCount === 1 ? '' : 's' }}
          found in regions this viewer doesn't display (e.g. headers, footers, or text boxes).
        </p>
      </div>
    </div>

    <!-- docx header/footer/text-box text: not shown, not markable, never sent to the LLM -->
    <div
      v-if="session.hasSession && session.activeHiddenTextParts.length"
      class="mx-4 mt-3 rounded-lg border border-gray-700/70 bg-gray-900/80 px-4 py-2 flex items-start gap-2.5"
      role="note"
    >
      <span
        class="flex-shrink-0 w-4 h-4 mt-0.5 rounded-full border border-gray-500/70 text-gray-300 flex items-center justify-center text-[9px] font-semibold font-sans"
        aria-hidden="true"
      >i</span>
      <p class="text-[11px] leading-relaxed text-gray-400">
        This document also has text in its <b class="text-gray-300">{{ hiddenPartsLabel }}</b>,
        which isn't shown here and can't be marked. It stays in your output exactly as it is
        and is <b class="text-gray-300">never sent to the LLM</b>.
      </p>
    </div>

    <!-- summary of the last "Replace file" (Undo / Dismiss) -->
    <ReplaceReportBanner v-if="session.hasSession" />

    <!-- empty state -->
    <div
      v-if="!session.hasSession"
      class="flex items-center justify-center h-full text-gray-600 text-sm select-none"
    >
      Upload a document to get started
    </div>

    <!-- docx / txt / tex -->
    <div
      v-else
      ref="contentEl"
      class="p-6 pb-16 max-w-3xl mx-auto leading-relaxed cursor-text"
      v-html="session.activeRenderedHtml"
    />

    <!-- transient toast (error = red, warning = amber) -->
    <div
      v-if="toast"
      class="absolute top-3 right-3 z-50 max-w-sm rounded-lg backdrop-blur px-3 py-2 shadow-lg flex items-start gap-2"
      :class="toast.kind === 'warning'
        ? 'border border-amber-700/60 bg-amber-950/90'
        : 'border border-red-800/60 bg-red-950/90'"
      role="alert"
    >
      <span
        class="flex-shrink-0 w-4 h-4 rounded-full border flex items-center justify-center text-[9px] font-semibold font-sans mt-0.5"
        :class="toast.kind === 'warning'
          ? 'border-amber-500/60 text-amber-300'
          : 'border-red-400/60 text-red-300'"
        aria-hidden="true"
      >!</span>
      <p
        class="text-[11px] leading-relaxed flex-1"
        :class="toast.kind === 'warning' ? 'text-amber-200' : 'text-red-200'"
      >{{ toast.text }}</p>
      <button
        class="text-xs flex-shrink-0 leading-none"
        :class="toast.kind === 'warning' ? 'text-amber-400 hover:text-amber-200' : 'text-red-400 hover:text-red-200'"
        title="Dismiss"
        @click="toast = null"
      >✕</button>
    </div>

    <!-- popover -->
    <div
      v-if="popover"
      ref="popoverEl"
      class="absolute z-50 bg-gray-800 border border-gray-700 rounded-lg shadow-xl p-1.5 flex gap-1 items-center"
      :style="{
        left: popover.x + 'px',
        top: popover.y + 'px',
        transform: 'translateX(-50%)',
      }"
    >
      <!-- phase 1: type selection -->
      <template v-if="!popover.pendingType">
        <button
          class="px-2.5 py-1 rounded text-xs font-medium bg-amber-600/20 text-amber-400 hover:bg-amber-600/40 transition-colors"
          @click="markAs('sensitive')"
        >
          Sensitive
        </button>
        <button
          class="px-2.5 py-1 rounded text-xs font-medium bg-blue-600/20 text-blue-400 hover:bg-blue-600/40 transition-colors"
          @click="markAs('tailor')"
        >
          Tailor
        </button>
        <button
          class="flex items-center justify-center text-gray-500 hover:text-blue-400 transition-colors px-1"
          title="Press Enter to mark as Tailor"
          @click="markAs('tailor')"
        >
          <svg xmlns="http://www.w3.org/2000/svg" class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="9 10 4 15 9 20"/>
            <path d="M20 4v7a4 4 0 0 1-4 4H4"/>
          </svg>
        </button>
        <button
          class="px-2.5 py-1 rounded text-xs text-gray-500 hover:text-gray-300 transition-colors"
          @click="closePopover"
        >
          ✕
        </button>
        <!-- re-attach a placeholder that lost its place in a file replace -->
        <select
          v-if="session.activeDetached.length"
          class="ml-0.5 max-w-44 rounded border border-red-800/60 bg-gray-900 px-1.5 py-1 text-xs text-red-200 focus:outline-none focus:ring-1 focus:ring-red-500"
          aria-label="Attach a detached placeholder to this text"
          title="Attach a placeholder that lost its place when the file was replaced"
          @change="attachDetached(($event.target as HTMLSelectElement).value)"
        >
          <option value="">Attach to…</option>
          <option v-for="d in session.activeDetached" :key="d.key" :value="d.key">
            {{ d.key }} ({{ d.type }})
          </option>
        </select>
      </template>

      <!-- phase 2: quick label naming -->
      <template v-else>
        <!-- type badge -->
        <span
          :class="popover.pendingType === 'tailor'
            ? 'text-blue-400 bg-blue-600/20 border-blue-700/50'
            : 'text-amber-400 bg-amber-600/20 border-amber-700/50'"
          class="px-2 py-0.5 rounded text-[10px] font-semibold border select-none capitalize"
        >{{ popover.pendingType }}</span>

        <!-- name input + duplicate error -->
        <div class="flex flex-col gap-0.5">
          <input
            ref="nameInputEl"
            v-model="quickLabelName"
            type="text"
            placeholder="placeholder name…"
            class="w-40 bg-gray-700 border rounded px-2 py-0.5 text-xs placeholder-gray-500 focus:outline-none focus:ring-1 transition-colors"
            :class="quickLabelDuplicate
              ? 'border-red-500/70 text-red-300 bg-red-950/40 focus:ring-red-500'
              : 'border-gray-600 text-gray-100 focus:ring-blue-500'"
            @keydown.enter.prevent="confirmQuickLabel"
            @keydown.esc.prevent="closePopover"
          />
          <p
            v-if="quickLabelDuplicate"
            class="text-[10px] text-red-400 leading-tight px-0.5"
          >Name already exists.</p>
        </div>

        <!-- enter hint -->
        <span
          class="flex items-center gap-0.5 text-gray-500 select-none"
          title="Press Enter to confirm, or click away to use auto-name"
        >
          <svg xmlns="http://www.w3.org/2000/svg" class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="9 10 4 15 9 20"/>
            <path d="M20 4v7a4 4 0 0 1-4 4H4"/>
          </svg>
        </span>

        <button
          class="px-2.5 py-1 rounded text-xs text-gray-500 hover:text-gray-300 transition-colors"
          @click="closePopover"
        >
          ✕
        </button>
      </template>
    </div>

    <!-- hover tooltip over an existing placeholder -->
    <div
      v-if="hoverTip"
      class="absolute z-40 pointer-events-none flex items-center gap-1.5 px-2 py-1 rounded-md bg-gray-900 border border-gray-700 shadow-lg whitespace-nowrap"
      :style="{
        left: hoverTip.x + 'px',
        top: hoverTip.y + 'px',
        transform: 'translate(-50%, calc(-100% - 6px))',
      }"
    >
      <span
        class="px-1.5 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wide select-none"
        :class="hoverTip.type === 'tailor'
          ? 'bg-blue-600/25 text-blue-300'
          : 'bg-amber-600/25 text-amber-300'"
      >{{ hoverTip.type }}</span>
      <span class="text-[11px] font-mono text-gray-300">{{ hoverTip.key }}</span>
    </div>

    <!-- right-click menu: delete an existing placeholder -->
    <div
      v-if="ctxMenu"
      ref="ctxMenuEl"
      class="absolute z-50 bg-gray-800 border border-gray-700 rounded-lg shadow-xl overflow-hidden min-w-[11rem]"
      :style="{ left: ctxMenu.x + 'px', top: ctxMenu.y + 'px' }"
    >
      <div class="flex items-center gap-1.5 px-3 py-1.5 border-b border-gray-700/70">
        <span
          class="px-1.5 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wide select-none"
          :class="ctxMenu.type === 'tailor'
            ? 'bg-blue-600/25 text-blue-300'
            : 'bg-amber-600/25 text-amber-300'"
        >{{ ctxMenu.type }}</span>
        <span class="text-[11px] font-mono text-gray-300 truncate">{{ ctxMenu.key }}</span>
      </div>
      <button
        class="w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs text-red-400 hover:bg-red-600/20 transition-colors"
        @click="deletePlaceholderFromMenu"
      >
        <span class="text-sm leading-none">✕</span>
        Delete placeholder
      </button>
    </div>

    <!-- resize handles on the hovered (or dragging) placeholder -->
    <template v-if="resizeHandles && !popover">
      <div
        class="ph-resize-handle"
        :style="handleStyle('start')"
        title="Drag to change where this placeholder starts"
        @mousedown="onHandleMouseDown('start', $event)"
      />
      <div
        class="ph-resize-handle"
        :style="handleStyle('end')"
        title="Drag to change where this placeholder ends"
        @mousedown="onHandleMouseDown('end', $event)"
      />
    </template>
    </div>
    </div><!-- /left column (switcher + scrolling document) -->

    <!-- expand tab for the empty start view only (no document, so nothing to
         scroll); with a session open the Help button lives in the document bar -->
    <button
      v-if="!howToUseOpen && !session.hasSession"
      type="button"
      class="absolute right-0 top-4 z-30 flex items-center gap-1 rounded-l-md border border-r-0 border-gray-700 bg-gray-800/95 px-1.5 py-2.5 text-[10px] font-semibold uppercase tracking-wider text-gray-400 shadow-lg backdrop-blur transition-colors hover:bg-gray-700 hover:text-gray-200"
      title="Show how to use"
      aria-label="Show how to use panel"
      @click="howToUseOpen = true"
    >
      <svg xmlns="http://www.w3.org/2000/svg" class="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <polyline points="15 18 9 12 15 6" />
      </svg>
      <span class="[writing-mode:vertical-rl] rotate-180">Help</span>
    </button>

    <!-- how-to-use sidebar — always visible; slides out/in from the right -->
    <div
      class="flex-shrink-0 overflow-hidden transition-[width] duration-300 ease-in-out"
      :class="howToUseOpen ? 'w-56 border-l border-gray-800' : 'w-0 border-l-0'"
    >
      <div
        class="h-full w-56 overflow-y-auto p-4 transition-transform duration-300 ease-in-out"
        :class="howToUseOpen ? 'translate-x-0' : 'translate-x-full'"
      >
      <div class="rounded-lg bg-gray-800/50 border border-gray-700/50 p-3">
        <div class="mb-2 flex items-center justify-between gap-2">
          <p class="text-[11px] font-semibold text-gray-400 uppercase tracking-wider">How to use</p>
          <button
            type="button"
            class="flex-shrink-0 rounded p-0.5 text-gray-500 transition-colors hover:bg-gray-700/60 hover:text-gray-300"
            title="Minimize help panel"
            aria-label="Minimize how to use panel"
            @click="howToUseOpen = false"
          >
            <svg xmlns="http://www.w3.org/2000/svg" class="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <polyline points="9 18 15 12 9 6" />
            </svg>
          </button>
        </div>
        <ol class="text-[11px] text-gray-500 space-y-1.5 list-decimal list-inside leading-relaxed">
          <li>Upload a <b class="text-gray-300">.docx</b>, <b class="text-gray-300">.txt</b>, or <b class="text-gray-300">.tex</b> resume in the left panel, or open a <b class="text-gray-300">saved session</b>.</li>
          <li><span class="text-blue-400">Highlight</span> text to mark as a <b class="text-blue-400">tailor</b> (LLM rewrites) or <b class="text-amber-400">sensitive</b> (local-only) placeholder.</li>
          <li>Paste the <b class="text-gray-300">job posting</b> in the left panel. Optional <b class="text-gray-300">Additional Instructions</b> under ACC are saved with the session and apply to the resume, including page-fit edits. <b class="text-gray-300">Final Instructions</b> below them also apply only to the resume: not saved, appended last, and they win over Additional Instructions on conflict. Use the separate saved <b class="text-gray-300">Cover letter instructions</b> box in the Cover Letter panel for the letter and its page-fit edits.</li>
          <!-- KNOB-MIRROR pages.default: How-to-use text quotes the default -->
          <li>Pick model &amp; settings in the top bar. <b class="text-gray-300">Pages</b> defaults to 1 for both the resume and the cover letter; clear the box to drop the page limit.</li>
          <li><b class="text-gray-400">Faux</b> (top bar): when on, the LLM may add plausible skills or experience that fit your profile and the job; when off, it only rewrites using facts already in your resume and ACC.</li>
          <li>Hit <b class="text-gray-300">Tailor Resume</b>.</li>
        </ol>
        <p
          class="mt-2.5 pt-2 border-t border-gray-700/50 flex gap-2 text-[10px] text-gray-500 leading-relaxed"
          role="note"
        >
          <span
            class="flex-shrink-0 w-4 h-4 rounded-full border border-gray-600 text-gray-400 flex items-center justify-center text-[9px] font-semibold font-sans"
            aria-label="Additional tip"
          >i</span>
          <span>In <b class="text-gray-400">Placeholders</b>, click the colored dot to switch between <b class="text-blue-400">tailor</b> and <b class="text-amber-400">sensitive</b>. Click a <b class="text-gray-400">key name</b> to rename it: <b class="text-gray-400">Enter</b> saves, <b class="text-gray-400">Esc</b> or clicking away cancels. Keys are forced to <b class="text-gray-400">lowercase_with_underscores</b>.</span>
        </p>
        <p
          class="mt-2.5 pt-2 border-t border-gray-700/50 flex gap-2 text-[10px] text-gray-500 leading-relaxed"
          role="note"
        >
          <span
            class="flex-shrink-0 w-4 h-4 rounded-full border border-gray-600 text-gray-400 flex items-center justify-center text-[9px] font-semibold font-sans"
            aria-label="Jump-to tip"
          >i</span>
          <span><b class="text-gray-400">Jump between the two panes:</b> click a <b class="text-gray-400">highlight</b> to scroll its row to the top of <b class="text-gray-400">Placeholders</b>; click a <b class="text-gray-400">placeholder row</b> to scroll the document to its highlight (with a brief <b class="text-green-400">green pulse</b>).</span>
        </p>
        <p
          class="mt-2.5 pt-2 border-t border-gray-700/50 flex gap-2 text-[10px] text-gray-500 leading-relaxed"
          role="note"
        >
          <span
            class="flex-shrink-0 w-4 h-4 rounded-full border border-gray-600 text-gray-400 flex items-center justify-center text-[9px] font-semibold font-sans"
            aria-label="Resize handles tip"
          >i</span>
          <span><b class="text-gray-400">Adjust a highlight's span:</b> hover it to reveal <b class="text-gray-400">handles</b> at each end, then drag to grow or shrink what the placeholder captures. Dropping a handle onto another placeholder is rejected (it flashes <b class="text-red-400">red</b>).</span>
        </p>
        <p
          class="mt-2.5 pt-2 border-t border-gray-700/50 flex gap-2 text-[10px] text-gray-500 leading-relaxed"
          role="note"
        >
          <span
            class="flex-shrink-0 w-4 h-4 rounded-full border border-gray-600 text-gray-400 flex items-center justify-center text-[9px] font-semibold font-sans"
            aria-label="Sensitive value tip"
          >i</span>
          <span><b class="text-amber-400">Sensitive</b> rows show your <b class="text-gray-400">highlight</b> above and a <b class="text-gray-400">text field</b> below. That field is the value stitched into the output (not sent to the LLM). It starts as a copy of the highlight. Change it if the resume shows a placeholder, or if you want different wording in the final file.</span>
        </p>
        <p
          class="mt-2.5 pt-2 border-t border-gray-700/50 flex gap-2 text-[10px] text-gray-500 leading-relaxed"
          role="note"
        >
          <span
            class="flex-shrink-0 w-4 h-4 rounded-full border border-gray-600 text-gray-400 flex items-center justify-center text-[9px] font-semibold font-sans"
            aria-label="Placeholder naming tip"
          >i</span>
          <span><b class="text-gray-400">Auto-naming</b> picks a short key from what you highlighted (simple values like email/phone get obvious names; longer text uses the most salient words). Keys are always <b class="text-gray-400">lowercase</b> with <b class="text-gray-400">underscores only</b>, spaces and hyphens become underscores. <b class="text-gray-400">Rename</b> anytime: in <b class="text-gray-400">Placeholders</b>, click a key name, edit, then press <b class="text-gray-400">Enter</b> to save (<b class="text-gray-400">Esc</b> or clicking away cancels).</span>
        </p>
        <p
          class="mt-2.5 pt-2 border-t border-amber-900/40 flex gap-2 text-[10px] text-amber-700/80 leading-relaxed"
          role="note"
        >
          <span
            class="flex-shrink-0 w-4 h-4 rounded-full border border-amber-700/60 text-amber-500 flex items-center justify-center text-[9px] font-semibold font-sans"
            aria-label="Auto-naming caution"
          >!</span>
          <span><b class="text-amber-500">Caution with auto-naming:</b> for long lists, the key may name one item rather than the whole (e.g. <b class="text-amber-400/80">vue</b> for a 9-library list). The LLM reads both the key and the full value, but a descriptive name like <b class="text-amber-400/80">tech_stack</b> or <b class="text-amber-400/80">frameworks_list</b> produces more reliable edits. Rename list-type placeholders manually.</span>
        </p>
        <p
          class="mt-2.5 pt-2 border-t border-gray-700/50 flex gap-2 text-[10px] text-gray-500 leading-relaxed"
          role="note"
        >
          <span
            class="flex-shrink-0 w-4 h-4 rounded-full border border-gray-600 text-gray-400 flex items-center justify-center text-[9px] font-semibold font-sans"
            aria-label="Quick label tip"
          >i</span>
          <span><b class="text-gray-400">Quick label</b> (top bar toggle, on by default) lets you type a custom name right after marking a selection. Press <b class="text-gray-400">Enter</b> to confirm, or click away to fall back to the auto-generated name. Turn it off to skip the naming step entirely.</span>
        </p>
        <p
          class="mt-2.5 pt-2 border-t border-teal-900/40 flex gap-2 text-[10px] text-teal-700/90 leading-relaxed"
          role="note"
        >
          <span
            class="flex-shrink-0 w-4 h-4 rounded-full border border-teal-700/60 text-teal-400 flex items-center justify-center text-[9px] font-semibold font-sans"
            aria-label="Reserved keys tip"
          >i</span>
          <span><b class="text-teal-400">Reserved keys</b> must be <b class="text-amber-400">sensitive</b> (never sent to the LLM). If you name a placeholder <b class="text-gray-400 font-mono">date_0</b>, it is auto-set to sensitive. Highlight a stand-in date (e.g. <b class="text-gray-400">July 7, 2026</b>) where the letter date should appear — on <b class="text-gray-400">Tailor</b> or <b class="text-gray-400">Generate Cover Letter</b>, today's date in <b class="text-gray-400">your local timezone</b> is injected automatically (<b class="text-gray-400">Month Day, Year</b>).</span>
        </p>
        <p
          class="mt-2.5 pt-2 border-t border-gray-700/50 flex gap-2 text-[10px] text-gray-500 leading-relaxed"
          role="note"
        >
          <span
            class="flex-shrink-0 w-4 h-4 rounded-full border border-gray-600 text-gray-400 flex items-center justify-center text-[9px] font-semibold font-sans"
            aria-label="Cover letter tables tip"
          >i</span>
          <span><b class="text-gray-400">Cover letters &amp; tables:</b> in an uploaded <b class="text-gray-400">.docx</b>, consecutive rows with exactly one <b class="text-blue-400">tailor placeholder</b> filling each cell become a requirement list. The LLM can write more or fewer rows while preserving the row formatting. In other tables, it can add or remove rows and edit cells without placeholders; placeholder-bearing cells are changed through their placeholder values.</span>
        </p>
        <p
          v-if="session.activeFileFormat === 'tex'"
          class="mt-2.5 pt-2 border-t border-amber-900/40 flex gap-2 text-[10px] text-amber-700/80 leading-relaxed"
          role="note"
        >
          <span
            class="flex-shrink-0 w-4 h-4 rounded-full border border-amber-700/60 text-amber-500 flex items-center justify-center text-[9px] font-semibold font-sans"
            aria-label="LaTeX caution"
          >!</span>
          <span><b class="text-amber-500">.tex files:</b> avoid selecting text that starts or ends mid-brace (e.g. selecting only part of <b class="text-amber-400/80">\textbf{word}</b>). Imbalanced <b class="text-amber-400/80">{ }</b> in a placeholder value can break LaTeX compilation. An amber warning appears if a selection looks risky.</span>
        </p>
      </div>
      </div>
    </div>
  </div>
</template>
