import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import type {
  CoverLetterInfo,
  DetachedPlaceholder,
  DocKind,
  ParseeAutoPlaceResponse,
  ParseeDocInfo,
  ReplaceReport,
  SavedCoverLetter,
  SessionDetail,
  DocumentElement,
  JinjaHazard,
  PlaceholderResponse,
  SessionSummary,
  SessionType,
} from '../api/client'
import {
  uploadFile as apiUpload,
  addPlaceholder as apiAddPh,
  removePlaceholder as apiRemovePh,
  updatePlaceholderType as apiUpdatePhType,
  updatePlaceholderValue as apiUpdatePlaceholderValue,
  renamePlaceholder as apiRenamePh,
  reorderPlaceholders as apiReorderPh,
  resizePlaceholder as apiResizePh,
  listSessions as apiListSessions,
  getSession as apiGetSession,
  updateSessionStarred as apiUpdateSessionStarred,
  renameSession as apiRenameSession,
  deleteSession as apiDeleteSession,
  deleteAllSessions as apiDeleteAllSessions,
  uploadCoverLetter as apiUploadCl,
  removeCoverLetter as apiRemoveCl,
  replaceDocumentFile as apiReplaceFile,
  undoReplaceFile as apiUndoReplace,
  dismissReplaceReport as apiDismissReplaceReport,
  reattachPlaceholder as apiReattachPh,
  discardDetachedPlaceholder as apiDiscardDetached,
  autoPlaceParsee as apiAutoPlaceParsee,
  listSavedCoverLetters as apiListSavedCoverLetters,
  linkCoverLetter as apiLinkCoverLetter,
  renameSavedDocument as apiRenameSavedDocument,
  deleteSavedDocument as apiDeleteSavedDocument,
  waitForApi,
} from '../api/client'
import { showFlash } from '../utils/flash'
import { cleanSessionName, sessionNameKey } from '../utils/sessionNames'

/** Delay after the last keystroke before a sensitive value is saved. */
// Sensitive-value edits save after a short pause (kept shorter than the text boxes).
const VALUE_SAVE_DEBOUNCE_MS = 600

// KNOB-MIRROR placeholder.key_rules: frontend copy used while typing a key
export function sanitizeKey(raw: string): string {
  let s = raw.toLowerCase().replace(/-/g, '_').replace(/\s+/g, '_')
  s = s.replace(/[^a-z0-9_]/g, '_').replace(/_+/g, '_').replace(/^_+|_+$/g, '')
  return s || 'field'
}

/**
 * Rebuild a record in the order given by *orderedKeys*. Any key present in
 * *source* but missing from *orderedKeys* is appended at the end (safety), so
 * the result never silently drops entries. Used for both reordering and
 * order-preserving renames (mirrors the backend's two rebuild helpers).
 */
export function rebuildPreservingOrder<T>(
  source: Record<string, T>,
  orderedKeys: string[],
): Record<string, T> {
  const rebuilt: Record<string, T> = {}
  for (const k of orderedKeys) {
    if (k in source) rebuilt[k] = source[k]
  }
  for (const k of Object.keys(source)) {
    if (!(k in rebuilt)) rebuilt[k] = source[k]
  }
  return rebuilt
}

/** The API's list order: starred first, then most recently updated. */
function sortSessions(list: SessionSummary[]): SessionSummary[] {
  return [...list].sort(
    (a, b) => Number(b.starred) - Number(a.starred) || b.updated_at.localeCompare(a.updated_at),
  )
}

export const useSessionStore = defineStore('session', () => {
  const sessionId = ref<string | null>(null)
  /** Unique, display-only name of the open session. */
  const sessionName = ref<string>('')
  const fileFormat = ref<string>('')
  const originalFilename = ref<string>('')
  const renderedHtml = ref<string>('')
  const rawText = ref<string>('')
  const documentStructure = ref<DocumentElement[]>([])
  const placeholders = ref<Record<string, PlaceholderResponse>>({})
  const texPdfUrl = ref<string | null>(null)
  const jinjaHazards = ref<JinjaHazard[]>([])
  const hiddenHazardCount = ref(0)
  /** docx header/footer/text-box regions holding text (kept local, never sent). */
  const hiddenTextParts = ref<string[]>([])
  /** File version (bumped by each replace) and what the last replace left. */
  const revision = ref(1)
  const detachedPlaceholders = ref<DetachedPlaceholder[]>([])
  const lastReplace = ref<ReplaceReport | null>(null)
  const isUploading = ref(false)
  const savedSessions = ref<SessionSummary[]>([])
  const pendingSessionStars = ref(new Set<string>())
  /** True while waiting for the API and/or fetching the saved-sessions list. */
  const isLoadingSessions = ref(false)
  /** Set when the saved-sessions list could not be loaded (API down). */
  const sessionsError = ref<string | null>(null)

  /* ── cover-letter sub-document ─────────────────────────────────── */
  const coverLetter = ref<CoverLetterInfo | null>(null)
  const isUploadingCl = ref(false)
  /** The cover-letter library: saved letters any session can use. */
  const savedCoverLetters = ref<SavedCoverLetter[]>([])
  /** Which document the viewer / placeholder list operate on. */
  const activeDoc = ref<DocKind>('resume')

  /* ── Parsee sessions (docs/PARSEE_RESUME.md) ───────────────────────
   * The resume above is the RecruiterResume; `parsee` is the ParseeResume.
   * Its placeholders mirror the RecruiterResume's by key name. */
  const sessionType = ref<SessionType>('standard')
  const parsee = ref<ParseeDocInfo | null>(null)
  const isParseeSession = computed(() => sessionType.value === 'parsee')

  /**
   * Cross-component signal: ask the placeholder list to scroll a given
   * placeholder into view (top-aligned when possible). A fresh object is
   * emitted each time so repeat clicks of the same key still trigger.
   */
  const scrollRequest = ref<{ key: string; nonce: number } | null>(null)
  let _scrollNonce = 0
  function requestScrollToPlaceholder(key: string) {
    _scrollNonce += 1
    scrollRequest.value = { key, nonce: _scrollNonce }
  }

  /**
   * Reciprocal of `scrollRequest`: ask the document viewer to scroll a given
   * placeholder's highlight into view (clicked from the placeholder list).
   */
  const scrollToHighlight = ref<{ key: string; nonce: number } | null>(null)
  let _highlightNonce = 0
  function requestScrollToHighlight(key: string) {
    _highlightNonce += 1
    scrollToHighlight.value = { key, nonce: _highlightNonce }
  }

  const hasSession = computed(() => sessionId.value !== null)

  /** True when another saved session (not *excludeId*) already uses *name*. */
  function isSessionNameTaken(name: string, excludeId?: string | null): boolean {
    const key = sessionNameKey(name)
    return savedSessions.value.some(
      (s) => s.session_id !== excludeId && sessionNameKey(s.name) === key,
    )
  }

  /** Sessions saved before names were unique can still share one; the list
   * tags them so they can be renamed. */
  const duplicateNameIds = computed(() => {
    const byKey = new Map<string, string[]>()
    for (const s of savedSessions.value) {
      const key = sessionNameKey(s.name)
      byKey.set(key, [...(byKey.get(key) ?? []), s.session_id])
    }
    return new Set([...byKey.values()].filter((ids) => ids.length > 1).flat())
  })
  const placeholderList = computed(() => Object.values(placeholders.value))
  const tailorPlaceholders = computed(() =>
    placeholderList.value.filter((p) => p.type === 'tailor'),
  )
  const sensitivePlaceholders = computed(() =>
    placeholderList.value.filter((p) => p.type === 'sensitive'),
  )
  /** True when the uploaded document contains template markers anywhere
   * (visible text or hidden regions like docx tables) — tailoring is blocked. */
  const hasJinjaHazards = computed(
    () => jinjaHazards.value.length > 0 || hiddenHazardCount.value > 0,
  )

  /* ── active-document views (resume ⇄ cover letter) ─────────────────
   * The document viewer and placeholder list bind to these so switching
   * `activeDoc` swaps the whole editing surface. Resume state stays in the
   * dedicated refs above (TopBar & pipeline always mean the resume). */
  const hasCoverLetterUpload = computed(() => !!coverLetter.value?.uploaded)
  const viewingCoverLetter = computed(() => activeDoc.value === 'cover_letter')
  const viewingParsee = computed(() => activeDoc.value === 'parsee')

  /** The active sub-document (cover letter or ParseeResume); null = resume. */
  const activeSub = computed<CoverLetterInfo | ParseeDocInfo | null>(() =>
    viewingCoverLetter.value ? coverLetter.value : viewingParsee.value ? parsee.value : null,
  )
  const viewingSub = computed(() => activeDoc.value !== 'resume')

  const activeRenderedHtml = computed(() =>
    viewingSub.value ? activeSub.value?.rendered_html ?? '' : renderedHtml.value,
  )
  const activeRawText = computed(() =>
    viewingSub.value ? activeSub.value?.raw_text ?? '' : rawText.value,
  )
  const activeStructure = computed<DocumentElement[]>(() =>
    viewingSub.value ? activeSub.value?.document_structure ?? [] : documentStructure.value,
  )
  const activePlaceholders = computed<Record<string, PlaceholderResponse>>(() =>
    viewingSub.value
      ? (activeSub.value?.placeholders ?? {}) as Record<string, PlaceholderResponse>
      : placeholders.value,
  )
  const activePlaceholderList = computed(() => Object.values(activePlaceholders.value))
  const activeJinjaHazards = computed<JinjaHazard[]>(() =>
    viewingSub.value ? activeSub.value?.jinja_hazards ?? [] : jinjaHazards.value,
  )
  const activeHiddenHazardCount = computed(() =>
    viewingSub.value ? activeSub.value?.hidden_hazard_count ?? 0 : hiddenHazardCount.value,
  )
  const activeHiddenTextParts = computed<string[]>(() =>
    viewingSub.value ? activeSub.value?.hidden_text_parts ?? [] : hiddenTextParts.value,
  )
  const activeRevision = computed(() =>
    viewingSub.value ? activeSub.value?.revision ?? 1 : revision.value,
  )
  const activeDetached = computed<DetachedPlaceholder[]>(() =>
    viewingSub.value ? activeSub.value?.detached_placeholders ?? [] : detachedPlaceholders.value,
  )
  const activeLastReplace = computed<ReplaceReport | null>(() =>
    viewingSub.value ? activeSub.value?.last_replace ?? null : lastReplace.value,
  )
  /** Keys the last replace changed or moved: marked for a quick review. */
  const activeReviewKeys = computed(() => new Set(
    (activeLastReplace.value?.items ?? [])
      .filter((i) => i.status === 'edited' || i.status === 'relocated')
      .map((i) => i.key),
  ))
  /** Sensitive placeholders left detached by a replace: runs are blocked
   * until they are re-attached or discarded (the server enforces it too). */
  const resumeDetachedSensitive = computed(() =>
    detachedPlaceholders.value.filter((d) => d.type === 'sensitive').map((d) => d.key),
  )
  const clDetachedSensitive = computed(() =>
    (coverLetter.value?.detached_placeholders ?? []).filter((d) => d.type === 'sensitive').map((d) => d.key),
  )
  const activeHasJinjaHazards = computed(
    () => activeJinjaHazards.value.length > 0 || activeHiddenHazardCount.value > 0,
  )
  const activeFileFormat = computed(() =>
    viewingSub.value ? activeSub.value?.file_format ?? '' : fileFormat.value,
  )
  /** The active document's file name. */
  const activeFilename = computed(() =>
    viewingSub.value ? activeSub.value?.original_filename ?? '' : originalFilename.value,
  )

  /** How the ParseeResume's placeholders get their values: `mirrored` keys
   * also exist in the RecruiterResume; `mismatched` mirrors differ in type
   * (Tailor is blocked); `textDiffers` mirrors started from different text
   * (a heads-up only: the RecruiterResume's value replaces it). */
  const parseeLinks = computed(() => {
    const own = (parsee.value?.placeholders ?? {}) as Record<string, PlaceholderResponse>
    const mirrored = new Set<string>()
    const mismatched: string[] = []
    const textDiffers = new Set<string>()
    for (const [key, ph] of Object.entries(own)) {
      const rec = placeholders.value[key]
      if (!rec) continue
      mirrored.add(key)
      if (rec.type !== ph.type) mismatched.push(key)
      else if (rec.selected_text !== ph.selected_text) textDiffers.add(key)
    }
    return { mirrored, mismatched, textDiffers }
  })
  const parseeDetachedSensitive = computed(() =>
    (parsee.value?.detached_placeholders ?? []).filter((d) => d.type === 'sensitive').map((d) => d.key),
  )
  const parseeHasJinjaHazards = computed(() =>
    (parsee.value?.jinja_hazards?.length ?? 0) > 0 || (parsee.value?.hidden_hazard_count ?? 0) > 0,
  )
  /** Why Tailor is blocked by the ParseeResume, or null (the server checks too). */
  const parseeBlockReason = computed<string | null>(() => {
    if (!isParseeSession.value) return null
    if (!parsee.value) return 'This Parsee session has no ParseeResume.'
    const bad = parseeLinks.value.mismatched
    if (bad.length) {
      return `ParseeResume placeholder${bad.length === 1 ? '' : 's'} ${bad.join(', ')} ` +
        `mirror${bad.length === 1 ? 's' : ''} a RecruiterResume placeholder of a different type. ` +
        'Give them the same type, or rename one.'
    }
    if (parseeHasJinjaHazards.value) {
      return 'The ParseeResume contains template markers; remove them from the file and replace it.'
    }
    const det = parseeDetachedSensitive.value
    if (det.length) {
      return `Sensitive ParseeResume placeholder${det.length === 1 ? '' : 's'} ${det.join(', ')} ` +
        'lost their place after a file replace. Re-attach or discard them first.'
    }
    return null
  })
  /** True when a CL upload contains template markers — CL generation is blocked. */
  const clHasJinjaHazards = computed(() => {
    const cl = coverLetter.value
    if (!cl?.uploaded) return false
    return (cl.jinja_hazards?.length ?? 0) > 0 || (cl.hidden_hazard_count ?? 0) > 0
  })

  /** Replace the CL placeholder map immutably so computeds re-run. */
  function _setClPlaceholders(map: Record<string, PlaceholderResponse>) {
    if (!coverLetter.value) return
    coverLetter.value = { ...coverLetter.value, placeholders: map }
  }

  /** Replace *doc*'s placeholder map immutably. */
  function _setPlaceholders(doc: DocKind, map: Record<string, PlaceholderResponse>) {
    if (doc === 'cover_letter') _setClPlaceholders(map)
    else if (doc === 'parsee') {
      if (parsee.value) parsee.value = { ...parsee.value, placeholders: map }
    } else placeholders.value = map
  }

  function reset() {
    sessionId.value = null
    sessionName.value = ''
    fileFormat.value = ''
    originalFilename.value = ''
    renderedHtml.value = ''
    rawText.value = ''
    documentStructure.value = []
    placeholders.value = {}
    texPdfUrl.value = null
    jinjaHazards.value = []
    hiddenHazardCount.value = 0
    hiddenTextParts.value = []
    revision.value = 1
    detachedPlaceholders.value = []
    lastReplace.value = null
    coverLetter.value = null
    sessionType.value = 'standard'
    parsee.value = null
    activeDoc.value = 'resume'
  }

  /** Resume document fields from a session detail (load / after a replace). */
  function _applyResumeDoc(data: SessionDetail) {
    fileFormat.value = data.file_format
    originalFilename.value = data.original_filename
    renderedHtml.value = data.rendered_html
    rawText.value = data.raw_text
    documentStructure.value = data.document_structure
    placeholders.value = data.placeholders as Record<string, PlaceholderResponse>
    texPdfUrl.value = data.tex_pdf_url
    jinjaHazards.value = data.jinja_hazards ?? []
    hiddenHazardCount.value = data.hidden_hazard_count ?? 0
    hiddenTextParts.value = data.hidden_text_parts ?? []
    revision.value = data.revision ?? 1
    detachedPlaceholders.value = data.detached_placeholders ?? []
    lastReplace.value = data.last_replace ?? null
  }

  /** Re-read *doc* from the server after a replace / undo / re-attach. */
  async function _refreshDoc(sid: string, doc: DocKind) {
    const data = await apiGetSession(sid)
    if (sessionId.value !== sid) return
    if (doc === 'resume') _applyResumeDoc(data)
    else if (doc === 'parsee') parsee.value = data.parsee ?? null
    else {
      coverLetter.value = data.cover_letter ?? null
      void loadSavedCoverLetters()
    }
  }

  /* ── replace file, keep placeholders ───────────────────────────── */

  /** Replace *doc*'s file with an edited copy. Pending sensitive-value edits
   * are saved first so they carry over. Returns the carry-over report. */
  async function replaceFile(doc: DocKind, file: File): Promise<ReplaceReport | undefined> {
    const sid = sessionId.value
    if (!sid) return
    const report = await withSavedPlaceholderValues(sid, () => apiReplaceFile(sid, doc, file))
    await _refreshDoc(sid, doc)
    return report
  }

  async function undoReplace(doc: DocKind) {
    const sid = sessionId.value
    if (!sid) return
    await withSavedPlaceholderValues(sid, () => apiUndoReplace(sid, doc))
    await _refreshDoc(sid, doc)
  }

  async function dismissReplaceReport(doc: DocKind) {
    const sid = sessionId.value
    if (!sid) return
    await apiDismissReplaceReport(sid, doc)
    if (sessionId.value !== sid) return
    if (doc === 'resume') lastReplace.value = null
    else if (doc === 'parsee') {
      if (parsee.value) parsee.value = { ...parsee.value, last_replace: null }
    } else if (coverLetter.value) coverLetter.value = { ...coverLetter.value, last_replace: null }
  }

  /** Attach a detached placeholder of the active document to new text. */
  async function reattachPlaceholder(key: string, text: string, start: number, end: number) {
    const sid = sessionId.value
    if (!sid) return
    const doc = activeDoc.value
    const ph = await apiReattachPh(sid, key, doc, { selected_text: text, start_offset: start, end_offset: end })
    await _refreshDoc(sid, doc)
    return ph
  }

  /** Replace every ParseeResume placeholder with mirrors of the
   * RecruiterResume's current ones (approximate placement). */
  async function autoPlaceParseeMirrors(): Promise<ParseeAutoPlaceResponse | null> {
    const sid = sessionId.value
    if (!sid || !parsee.value) return null
    const res = await apiAutoPlaceParsee(sid)
    await _refreshDoc(sid, 'parsee')
    return res
  }

  async function discardDetached(key: string) {
    const sid = sessionId.value
    if (!sid) return
    const doc = activeDoc.value
    await apiDiscardDetached(sid, key, doc)
    await _refreshDoc(sid, doc)
  }

  /** Upload *file* as a new session called *name* (409 if the name is taken).
   * With *parseeFile* it is a Parsee session (*file* = RecruiterResume). */
  async function upload(file: File, name: string, parseeFile?: File) {
    isUploading.value = true
    try {
      const res = await apiUpload(file, cleanSessionName(name), parseeFile)
      sessionId.value = res.session_id
      sessionName.value = res.name
      fileFormat.value = res.file_format
      originalFilename.value = file.name
      renderedHtml.value = res.rendered_html
      rawText.value = res.raw_text
      documentStructure.value = res.document_structure
      texPdfUrl.value = res.tex_pdf_url
      jinjaHazards.value = res.jinja_hazards ?? []
      hiddenHazardCount.value = res.hidden_hazard_count ?? 0
      hiddenTextParts.value = res.hidden_text_parts ?? []
      revision.value = 1
      detachedPlaceholders.value = []
      lastReplace.value = null
      placeholders.value = {}
      coverLetter.value = null
      sessionType.value = res.session_type ?? 'standard'
      parsee.value = res.parsee ?? null
      activeDoc.value = 'resume'
      await loadSessions()
    } finally {
      isUploading.value = false
    }
  }

  async function uploadCoverLetter(file: File) {
    if (!sessionId.value) return
    isUploadingCl.value = true
    try {
      const res = await apiUploadCl(sessionId.value, file)
      coverLetter.value = res.cover_letter
      activeDoc.value = 'cover_letter'
    } finally {
      isUploadingCl.value = false
      void loadSavedCoverLetters()
    }
  }

  async function removeCoverLetter() {
    if (!sessionId.value) return
    await apiRemoveCl(sessionId.value)
    coverLetter.value = null
    activeDoc.value = 'resume'
    void loadSavedCoverLetters()
  }

  /* ── saved cover letters (library) ─────────────────────────────── */

  async function loadSavedCoverLetters() {
    try {
      savedCoverLetters.value = await apiListSavedCoverLetters()
    } catch (err) {
      console.error('Could not load saved cover letters', err)
    }
  }

  /** Use a saved cover letter in the open session. */
  async function linkCoverLetter(documentId: string) {
    const sid = sessionId.value
    if (!sid) return
    const res = await apiLinkCoverLetter(sid, documentId)
    if (sessionId.value === sid) {
      coverLetter.value = res.cover_letter
      activeDoc.value = 'cover_letter'
    }
    await loadSavedCoverLetters()
  }

  /** Rename a saved cover letter (throws on 409). */
  async function renameSavedCoverLetter(documentId: string, name: string) {
    const res = await apiRenameSavedDocument(documentId, name)
    savedCoverLetters.value = savedCoverLetters.value.map((d) =>
      d.document_id === documentId ? { ...d, name: res.name } : d,
    )
    if (coverLetter.value?.document_id === documentId) {
      coverLetter.value = { ...coverLetter.value, document_name: res.name }
    }
  }

  /** Delete a saved cover letter (throws on 409 while in use). */
  async function deleteSavedCoverLetter(documentId: string) {
    await apiDeleteSavedDocument(documentId)
    savedCoverLetters.value = savedCoverLetters.value.filter((d) => d.document_id !== documentId)
  }

  /* All placeholder actions operate on the ACTIVE document — the viewer and
   * the placeholder list are always looking at the same doc. */

  async function addPlaceholder(
    selectedText: string,
    startOffset: number,
    endOffset: number,
    type: 'tailor' | 'sensitive',
    key?: string,
    value?: string,
  ) {
    if (!sessionId.value) return
    const doc = activeDoc.value
    const ph = await apiAddPh({
      session_id: sessionId.value,
      selected_text: selectedText,
      start_offset: startOffset,
      end_offset: endOffset,
      type,
      key,
      value,
      doc,
    })
    _setPlaceholders(doc, { ...activePlaceholders.value, [ph.key]: ph })
    return ph
  }

  async function removePlaceholder(key: string) {
    if (!sessionId.value) return
    const sid = sessionId.value
    const doc = activeDoc.value
    await withSavedPlaceholderValues(sid, () => apiRemovePh(sid, key, doc))
    if (sessionId.value !== sid || activeDoc.value !== doc) return
    const copy = { ...activePlaceholders.value }
    delete copy[key]
    _setPlaceholders(doc, copy)
  }

  async function renamePlaceholder(oldKey: string, newKey: string) {
    if (!sessionId.value || !activePlaceholders.value[oldKey]) return
    const sid = sessionId.value
    const doc = activeDoc.value
    const updated = await withSavedPlaceholderValues(sid, () => apiRenamePh(sid, oldKey, newKey, doc))
    if (sessionId.value !== sid || activeDoc.value !== doc) return updated
    // Rebuild preserving order so the renamed row keeps its position
    // instead of jumping to the bottom.
    const current = activePlaceholders.value
    const renamedMap = { ...current, [updated.key]: updated }
    delete renamedMap[oldKey]
    const orderedKeys = Object.keys(current).map((k) =>
      k === oldKey ? updated.key : k,
    )
    const rebuilt = rebuildPreservingOrder(renamedMap, orderedKeys)
    _setPlaceholders(doc, rebuilt)
    return updated
  }

  async function togglePlaceholderType(key: string) {
    if (!sessionId.value || !activePlaceholders.value[key]) return
    const sid = sessionId.value
    const doc = activeDoc.value
    const current = activePlaceholders.value[key].type
    const newType = current === 'tailor' ? 'sensitive' : 'tailor'
    const updated = await withSavedPlaceholderValues(sid, () =>
      apiUpdatePhType(sid, key, newType as 'tailor' | 'sensitive', doc),
    )
    if (sessionId.value !== sid || activeDoc.value !== doc) return updated
    _setPlaceholders(doc, { ...activePlaceholders.value, [key]: updated })
    return updated
  }

  type ValueEdit = { sessionId: string; doc: DocKind; key: string; value: string; revision: number }
  /** Keep unsaved edits until the server acknowledges them, including while
   * their request is in flight. Each edit retains its original session. */
  const _pendingValues = new Map<string, ValueEdit>()
  const _valueSaveTimers = new Map<string, ReturnType<typeof setTimeout>>()
  const _savedValueRevisions = new Map<string, number>()
  const _valueSaveQueues = new Map<string, Promise<unknown>>()
  let _valueRevision = 0

  const valueEditKey = (edit: ValueEdit) => `${edit.sessionId}:${edit.doc}:${edit.key}`

  /** Serialize saves and run starts per session. A start is queued together
   * with its captured edits, so later edits cannot overtake its snapshot. */
  function queueValueWork<T>(sid: string, work: () => Promise<T>): Promise<T> {
    const previous = _valueSaveQueues.get(sid)
    const result = previous ? previous.catch(() => {}).then(work) : work()
    _valueSaveQueues.set(sid, result)
    void result.finally(() => {
      if (_valueSaveQueues.get(sid) === result) _valueSaveQueues.delete(sid)
    }).catch(() => {})
    return result
  }

  function captureValueEdits(sid: string): ValueEdit[] {
    const edits = [..._pendingValues.values()].filter((edit) => edit.sessionId === sid)
    for (const edit of edits) {
      const key = valueEditKey(edit)
      const timer = _valueSaveTimers.get(key)
      if (timer) clearTimeout(timer)
      _valueSaveTimers.delete(key)
    }
    return edits
  }

  async function saveValueEdits(edits: ValueEdit[]) {
    for (const edit of edits) {
      const key = valueEditKey(edit)
      if ((_savedValueRevisions.get(key) ?? 0) >= edit.revision) continue
      try {
        await apiUpdatePlaceholderValue(edit.sessionId, edit.key, edit.value, edit.doc)
        _savedValueRevisions.set(key, edit.revision)
        if (_pendingValues.get(key)?.revision === edit.revision) _pendingValues.delete(key)
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : String(err)
        showFlash(`Could not save the value of ${edit.key}: ${msg}`, 'error')
        throw err // a run must not start with stale sensitive values
      }
    }
  }

  /** Flush pending AND in-flight saves before navigation or placeholder edits. */
  function flushPlaceholderValues(sid = sessionId.value): Promise<void> {
    if (!sid) return Promise.resolve()
    const edits = captureValueEdits(sid)
    return queueValueWork(sid, () => saveValueEdits(edits))
  }

  /** Save exactly the values visible at the click, then start the server's
   * snapshot. Edits typed while awaiting saves remain queued for the next run. */
  function withSavedPlaceholderValues<T>(sid: string, start: () => Promise<T>): Promise<T> {
    const edits = captureValueEdits(sid)
    return queueValueWork(sid, async () => {
      await saveValueEdits(edits)
      return start()
    })
  }

  if (typeof window !== 'undefined') {
    window.addEventListener('pagehide', () => {
      // Value PATCHes use keepalive. Like the other autosaved fields, unload
      // is best effort; normal navigation awaits the full queue above.
      for (const sid of new Set([..._pendingValues.values()].map((edit) => edit.sessionId))) {
        void flushPlaceholderValues(sid).catch(() => {})
      }
    })
  }

  /** Edit a sensitive placeholder's real value: updates the UI at once and
   * saves to the session shortly after typing stops (it used to stay in the
   * browser only, so renders kept the captured text). */
  function updatePlaceholderValue(key: string, value: string) {
    if (!activePlaceholders.value[key]) return
    const doc = activeDoc.value
    const map = {
      ...activePlaceholders.value,
      [key]: { ...activePlaceholders.value[key], value },
    }
    _setPlaceholders(doc, map)

    const sid = sessionId.value
    if (!sid) return
    const edit = { sessionId: sid, doc, key, value, revision: ++_valueRevision }
    const timerKey = valueEditKey(edit)
    _pendingValues.set(timerKey, edit)
    const pending = _valueSaveTimers.get(timerKey)
    if (pending) clearTimeout(pending)
    _valueSaveTimers.set(timerKey, setTimeout(() => {
      _valueSaveTimers.delete(timerKey)
      void queueValueWork(sid, () => saveValueEdits([edit])).catch(() => {})
    }, VALUE_SAVE_DEBOUNCE_MS))
  }

  /**
   * Move an existing placeholder's start/end boundary. Throws on 409 (overlap)
   * so the caller can revert + flash; on success the map is updated in place.
   */
  async function resizePlaceholder(key: string, start: number, end: number) {
    if (!sessionId.value || !activePlaceholders.value[key]) return
    const sid = sessionId.value
    const doc = activeDoc.value
    const updated = await withSavedPlaceholderValues(sid, () => apiResizePh(sid, key, start, end, doc))
    if (sessionId.value !== sid || activeDoc.value !== doc) return updated
    _setPlaceholders(doc, { ...activePlaceholders.value, [key]: updated })
    return updated
  }

  async function reorderPlaceholders(orderedKeys: string[]) {
    if (!sessionId.value) return
    const doc = activeDoc.value
    const rebuilt = rebuildPreservingOrder(activePlaceholders.value, orderedKeys)
    // optimistic — list reflects new order immediately
    _setPlaceholders(doc, rebuilt)
    try {
      await apiReorderPh(sessionId.value, Object.keys(rebuilt), doc)
    } catch {
      /* keep optimistic order; backend resyncs on next session load */
    }
  }

  async function loadSessions() {
    isLoadingSessions.value = true
    sessionsError.value = null
    try {
      savedSessions.value = await apiListSessions()
    } catch (e: unknown) {
      sessionsError.value = e instanceof Error ? e.message : String(e)
    } finally {
      isLoadingSessions.value = false
    }
  }

  async function toggleSessionStar(id: string) {
    const entry = savedSessions.value.find((s) => s.session_id === id)
    if (!entry || pendingSessionStars.value.has(id)) return

    const starred = !entry.starred
    pendingSessionStars.value.add(id)
    try {
      await apiUpdateSessionStarred(id, starred)
      savedSessions.value = sortSessions(
        savedSessions.value.map((s) => s.session_id === id ? { ...s, starred } : s),
      )
    } catch {
      showFlash('Could not update the session star. Try again.', 'error')
    } finally {
      pendingSessionStars.value.delete(id)
    }
  }

  /** Rename a saved session. Throws on failure (409: name taken). */
  async function renameSession(id: string, name: string) {
    const res = await apiRenameSession(id, cleanSessionName(name))
    savedSessions.value = savedSessions.value.map((s) =>
      s.session_id === id ? { ...s, name: res.name } : s,
    )
    if (sessionId.value === id) sessionName.value = res.name
  }

  /**
   * App-start data load. Waits for the API to answer `/health` (uvicorn can
   * take a while to import the app on a cold start, long after Vite is up),
   * then loads the model list and the saved sessions together. Without the
   * wait, the first requests fail against the not-yet-bound proxy target and
   * the UI stays empty until a manual reload.
   */
  async function bootstrap() {
    isLoadingSessions.value = true
    sessionsError.value = null
    try {
      const ready = await waitForApi()
      if (!ready) {
        sessionsError.value = 'API not reachable'
        return
      }
      // lazy import avoids the session ⇄ pipeline circular dependency
      const { usePipelineStore } = await import('./pipeline')
      const pipeline = usePipelineStore()
      await Promise.all([
        pipeline.loadModels(), loadSessions(), pipeline.loadVoiceGuide(), loadSavedCoverLetters(),
      ])
    } finally {
      isLoadingSessions.value = false
    }
  }

  async function loadSession(id: string) {
    const data = await apiGetSession(id)
    sessionId.value = data.session_id
    sessionName.value = data.name
    _applyResumeDoc(data)
    coverLetter.value = data.cover_letter ?? null
    sessionType.value = data.session_type ?? 'standard'
    parsee.value = data.parsee ?? null
    activeDoc.value = 'resume'

    // Restore saved session text and preferences (lazy import avoids circular dep).
    const { usePipelineStore } = await import('./pipeline')
    const pipeline = usePipelineStore()
    pipeline.replaceAcc(data.acc ?? '')
    pipeline.replaceAdditionalInstructions(data.additional_instructions ?? '')
    pipeline.replaceClInstructions(data.cl_instructions ?? '')
    pipeline.applyModelPrefs(data.model_prefs ?? {})
    pipeline.applyAutoGenCl(data.auto_generate_cover_letter)
    // A run started earlier (before a reload or session switch) may still be
    // going: follow it again so its Cancel button and result come back.
    void pipeline.reattachRun(data.session_id)
  }

  /** Refresh only the cover-letter slot from the server (e.g. after a
   * generation run updated staleness/outputs server-side). */
  async function refreshCoverLetter() {
    if (!sessionId.value) return
    const data = await apiGetSession(sessionId.value)
    coverLetter.value = data.cover_letter ?? null
  }

  async function removeSession(id: string) {
    await apiDeleteSession(id)
    savedSessions.value = savedSessions.value.filter((s) => s.session_id !== id)
    if (sessionId.value === id) reset()
  }

  async function removeAllSessions() {
    await apiDeleteAllSessions()
    savedSessions.value = []
    reset()
  }

  return {
    sessionId,
    sessionName,
    isSessionNameTaken,
    duplicateNameIds,
    renameSession,
    fileFormat,
    originalFilename,
    renderedHtml,
    rawText,
    documentStructure,
    placeholders,
    texPdfUrl,
    jinjaHazards,
    hiddenHazardCount,
    hiddenTextParts,
    isUploading,
    savedSessions,
    pendingSessionStars,
    isLoadingSessions,
    sessionsError,
    hasSession,
    placeholderList,
    tailorPlaceholders,
    sensitivePlaceholders,
    hasJinjaHazards,
    coverLetter,
    isUploadingCl,
    savedCoverLetters,
    loadSavedCoverLetters,
    linkCoverLetter,
    renameSavedCoverLetter,
    deleteSavedCoverLetter,
    activeDoc,
    hasCoverLetterUpload,
    viewingCoverLetter,
    viewingParsee,
    viewingSub,
    activeFilename,
    sessionType,
    isParseeSession,
    parsee,
    parseeLinks,
    parseeDetachedSensitive,
    parseeHasJinjaHazards,
    parseeBlockReason,
    activeRenderedHtml,
    activeRawText,
    activeStructure,
    activePlaceholders,
    activePlaceholderList,
    activeJinjaHazards,
    activeHiddenHazardCount,
    activeHiddenTextParts,
    activeHasJinjaHazards,
    activeFileFormat,
    activeRevision,
    activeDetached,
    activeLastReplace,
    activeReviewKeys,
    resumeDetachedSensitive,
    clDetachedSensitive,
    revision,
    detachedPlaceholders,
    lastReplace,
    replaceFile,
    undoReplace,
    dismissReplaceReport,
    reattachPlaceholder,
    discardDetached,
    autoPlaceParseeMirrors,
    clHasJinjaHazards,
    uploadCoverLetter,
    removeCoverLetter,
    refreshCoverLetter,
    reset,
    upload,
    addPlaceholder,
    removePlaceholder,
    renamePlaceholder,
    togglePlaceholderType,
    updatePlaceholderValue,
    flushPlaceholderValues,
    withSavedPlaceholderValues,
    reorderPlaceholders,
    resizePlaceholder,
    scrollRequest,
    requestScrollToPlaceholder,
    scrollToHighlight,
    requestScrollToHighlight,
    bootstrap,
    loadSessions,
    loadSession,
    toggleSessionStar,
    removeSession,
    removeAllSessions,
  }
})
