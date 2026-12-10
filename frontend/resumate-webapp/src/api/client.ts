const BASE = '/api'

async function request<T>(url: string, opts?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${url}`, opts)
  if (!res.ok) {
    const body = await res.text()
    throw new Error(`${res.status}: ${body}`)
  }
  return res.json() as Promise<T>
}

/* ── types mirroring backend Pydantic models ────────────────────── */

export interface DocumentElement {
  id: string
  type: string
  text: string
  offset: number
}

/** A pre-existing template-delimiter sequence found in the uploaded document
 * (offsets into raw_text). Its presence disables tailoring for the session. */
export interface JinjaHazard {
  start: number
  end: number
  text: string
}

export interface UploadResponse {
  session_id: string
  /** Unique, display-only session name. */
  name: string
  rendered_html: string
  raw_text: string
  document_structure: DocumentElement[]
  file_format: string
  tex_pdf_url: string | null
  jinja_hazards: JinjaHazard[]
  hidden_hazard_count: number
  /** docx regions with text the viewer doesn't show ('header', 'footer',
   * 'text box'). Kept in the output, never sent to the LLM. */
  hidden_text_parts?: string[]
  /** 'standard' | 'parsee'. Parsee sessions also return their ParseeResume. */
  session_type?: SessionType
  parsee?: ParseeDocInfo | null
  /** Set for Parsee sessions, which start with Auto-Generate Cover Letter off. */
  auto_generate_cover_letter?: boolean | null
}

/** 'parsee' = a two-file session: RecruiterResume (the resume) + ParseeResume
 * (docs/PARSEE_RESUME.md). */
export type SessionType = 'standard' | 'parsee'

/** The resume (RecruiterResume in a Parsee session), the cover letter, or the
 * ParseeResume of a Parsee session. */
export type DocKind = 'resume' | 'cover_letter' | 'parsee'

/* ── replace file, keep placeholders ─────────────────────────────── */

/** A placeholder that lost its place when the file was replaced. It keeps
 * its key, type and value until re-attached to new text or discarded. */
export interface DetachedPlaceholder {
  key: string
  type: string
  selected_text: string
  start_offset: number
  end_offset: number
  value: string | null
  /** Index in the list before the replace. */
  position: number
  /** The placeholder it followed; re-attaching puts it back after that one. */
  after: string | null
}

export type ReplaceStatus = 'exact' | 'edited' | 'relocated' | 'detached'

export interface ReplaceItem {
  key: string
  type: string
  status: ReplaceStatus
  old_text: string
  new_text: string | null
  similarity: number
}

/** How each placeholder was carried over by the last file replace. */
export interface ReplaceReport {
  doc: DocKind
  revision: number
  original_filename: string
  replaced_at: string
  counts: Record<ReplaceStatus, number>
  items: ReplaceItem[]
  frozen_outputs: number
  freeze_failed: number
}

/** Fields shared by the resume (session root) and the cover letter. */
export interface RevisionFields {
  revision?: number
  detached_placeholders?: DetachedPlaceholder[]
  last_replace?: ReplaceReport | null
}

export interface PlaceholderCreate {
  session_id: string
  selected_text: string
  start_offset: number
  end_offset: number
  key?: string
  type: 'tailor' | 'sensitive'
  value?: string
  doc?: DocKind
}

export interface PlaceholderResponse {
  key: string
  type: string
  selected_text: string
  start_offset: number
  end_offset: number
  value: string | null
  warning: string | null
  reserved_note: string | null
}

/** The ParseeResume of a Parsee session (always .docx). */
export interface ParseeDocInfo extends RevisionFields {
  file_format: string
  original_filename: string | null
  rendered_html: string
  raw_text: string
  document_structure: DocumentElement[]
  placeholders: Record<string, PlaceholderResponse>
  template_generated: boolean
  jinja_hazards: JinjaHazard[]
  hidden_hazard_count: number
  hidden_text_parts?: string[]
}

/** The ParseeResume made with one resume output. */
export interface ParseeResult {
  status: 'ok' | 'failed'
  preview_html: string | null
  download_url: string | null
  summary: string
  error: string | null
  model: string | null
  /** Keys that took the RecruiterResume's first-pass value. */
  mirrored_keys: string[]
  /** ParseeResume-only keys the follow-up call changed. */
  written_keys: string[]
  /** ParseeResume-only bullets the follow-up call removed for this posting. */
  removed_keys: string[]
  /** Original -> generated values of the written (and removed) keys. */
  diffs: FieldDiff[]
}

export interface TailorRequest {
  session_id: string
  job_posting: string
  acc: string
  model?: string
  /** Page-fit edits + posting declutter; omitted = same as `model`. */
  retry_model?: string
  moddeg: string
  faux: boolean
  pages?: number | null
  timezone?: string
  additional_instructions?: string
  /** Run-only; never stored on the session. Appended last to the prompt. */
  final_instructions?: string
}

export interface PageInfo {
  page_count: number
  last_page_fill_pct: number
  target_pages: number | null
  within_target: boolean
}

export interface ChangeLogEntry {
  stage: 'initial' | 'auto_retry' | 'manual_retry'
  label: string
  /** Legacy per-key changes list; only older outputs have it. */
  text: string
  /** 2-3 sentence high-level summary of the sort of changes made this stage. */
  summary: string
  page_count: number | null
  target_pages: number | null
}

export interface StageDownload {
  stage: 'initial' | 'auto_retry' | 'manual_retry'
  label: string
  pdf_url: string | null
  tex_url: string | null
}

export interface FieldDiff {
  key: string
  old: string
  new: string
  change_type: 'added' | 'removed' | 'modified'
}

export interface StageDiff {
  stage: 'initial' | 'auto_retry' | 'manual_retry'
  label: string
  stage_index: number
  vs_original: FieldDiff[]
  vs_previous: FieldDiff[]
  previous_label: string
}

export interface TailorResponse {
  output_id: string
  preview_html: string
  download_url: string
  page_info: PageInfo | null
  can_retry: boolean
  retry_number: number
  /** Legacy; no longer produced. */
  changes_made: string | null
  changes_summary: string | null
  changes_log: ChangeLogEntry[]
  render_error: string | null
  stage_downloads: StageDownload[]
  stage_diffs: StageDiff[]
  /** The first call's key_words_identified, most important first. */
  keywords: string[]
  /** Key words the final values no longer contain. */
  keywords_missing: string[]
  /** The posting as the LLM saw it. */
  posting_clean: string | null
  /** 'decluttered' | 'cached' | 'skipped' | 'rejected' | 'failed: ...' */
  declutter_status: string | null
  retry_model: string | null
  /** Parsee sessions only: the ParseeResume made with this output. */
  parsee?: ParseeResult | null
}

export interface SessionSummary {
  session_id: string
  /** Saved name, or the file name without its extension for sessions saved
   * before names existed. Unique for new and renamed sessions. */
  name: string
  file_format: string
  original_filename: string
  placeholder_count: number
  created_at: string
  updated_at: string
  starred: boolean
  session_type?: SessionType
}

/** The cover-letter sub-document attached to a resume session.
 * `uploaded=false` means the slot only holds freeform-generated outputs. */
/** A saved cover letter in the library (GET /documents). */
export interface SavedCoverLetter {
  document_id: string
  kind: 'cover_letter'
  name: string
  file_format: string
  original_filename: string | null
  placeholder_count: number
  created_at: string
  updated_at: string
  /** Sessions currently using it. */
  sessions: { session_id: string; name: string }[]
}

export interface CoverLetterInfo extends RevisionFields {
  /** The saved (library) letter this session uses; null for letters embedded
   * in older sessions and for freeform-only slots. */
  document_id?: string | null
  document_name?: string | null
  /** How many OTHER sessions use the same saved letter. */
  shared_session_count?: number
  uploaded: boolean
  file_format: string
  original_filename: string | null
  rendered_html: string
  raw_text: string
  document_structure: DocumentElement[]
  placeholders: Record<string, PlaceholderResponse>
  template_generated: boolean
  outputs: unknown[]
  jinja_hazards: JinjaHazard[]
  hidden_hazard_count: number
  /** docx regions with text the viewer doesn't show ('header', 'footer',
   * 'text box'). Kept in the output, never sent to the LLM. */
  hidden_text_parts?: string[]
  tex_pdf_url: string | null
  stale: boolean
}

export interface CoverLetterUploadResponse {
  session_id: string
  cover_letter: CoverLetterInfo
}

export interface TableActionLogEntry {
  description: string
  status: 'applied' | 'rejected'
  reason: string | null
}

export interface CoverLetterResponse {
  output_id: string
  mode: 'template' | 'freeform'
  file_format: string
  preview_html: string
  download_url: string
  page_info: PageInfo | null
  retry_count: number
  /** Legacy; no longer produced. */
  changes_made: string | null
  changes_summary: string | null
  changes_log: ChangeLogEntry[]
  stage_diffs: StageDiff[]
  table_actions: TableActionLogEntry[]
  based_on_output_id: string
  stale: boolean
  model: string | null
  retry_model: string | null
  /** Which voice guide the letter used. */
  voice_guide: 'custom' | 'default'
  /** Notes from the local checks (e.g. a voice-rule repair). */
  checks: string[]
}

/** Model pickers remembered per session; '' = default / same as init. */
export interface ModelPrefs {
  resume?: string
  resume_retry?: string
  cl?: string
  cl_retry?: string
}

export interface VoiceGuideStatus {
  custom: boolean
  path: string
}

export interface SessionDetail extends RevisionFields {
  session_id: string
  name: string
  file_format: string
  original_filename: string
  created_at: string
  updated_at: string
  starred: boolean
  rendered_html: string
  raw_text: string
  document_structure: DocumentElement[]
  placeholders: Record<string, PlaceholderResponse>
  template_generated: boolean
  outputs: unknown[]
  tex_pdf_url: string | null
  acc: string
  additional_instructions: string
  cl_instructions: string
  auto_generate_cover_letter: boolean
  model_prefs: ModelPrefs
  jinja_hazards: JinjaHazard[]
  hidden_hazard_count: number
  /** docx regions with text the viewer doesn't show ('header', 'footer',
   * 'text box'). Kept in the output, never sent to the LLM. */
  hidden_text_parts?: string[]
  cover_letter: CoverLetterInfo | null
  session_type?: SessionType
  parsee?: ParseeDocInfo | null
}

/** Relative token-pricing tier, defined per model in the backend MODELS dict. */
export type ModelTier = 'high' | 'medium' | 'light'

export interface ModelInfo {
  key: string
  tier: ModelTier
}

export interface ModelsResponse {
  models: ModelInfo[]
  default_model: string
}

/* ── background runs (backend/api/runs.py) ──────────────────────── */

export type RunKind = 'tailor' | 'retry' | 'cover_letter' | 'parsee'
export type RunStatus = 'running' | 'committing' | 'succeeded' | 'failed' | 'cancelled'

/** HTTP 202 reply of /tailor, /retry and /cover-letter/generate. */
export interface RunStartResponse {
  run_id: string
  kind: RunKind
  status: RunStatus
}

export interface RunStatusResponse<T = unknown> {
  run_id: string
  session_id: string
  kind: RunKind
  status: RunStatus
  /** Human-readable current step, e.g. "Calling claude/opus-5.5". */
  stage: string
  elapsed_s: number
  /** TailorResponse (tailor/retry) or CoverLetterResponse once succeeded. */
  result: T | null
  error: string | null
  /** HTTP-style code of the failure (502 = LLM call failed). */
  error_code: number | null
  /** Cancel reply only: the run had already saved its result. */
  late: boolean
  /** The run's thread has exited (a cancelled run settles once its
   * in-flight step, e.g. an LLM call, returns). */
  settled: boolean
  /** Cancelled runs only: LLM replies that arrived and were thrown away. */
  ignored_replies: number
}

/* ── API calls ──────────────────────────────────────────────────── */

/**
 * Poll `/health` until the backend answers (or *timeoutMs* elapses).
 *
 * In dev the Vite proxy is up seconds before uvicorn has finished importing
 * the app; requests fired at mount would fail (proxy 500 / ECONNREFUSED) and
 * never be retried. Callers await this before the initial data loads.
 */
// KNOB ui.api_health: cold-start health poll: total timeout, start delay, backoff cap
export async function waitForApi(timeoutMs = 120_000): Promise<boolean> {
  const start = Date.now()
  let delay = 300
  while (Date.now() - start < timeoutMs) {
    try {
      const res = await fetch(`${BASE}/health`, { cache: 'no-store' })
      if (res.ok) return true
    } catch {
      /* network error / proxy not ready — retry */
    }
    await new Promise((r) => setTimeout(r, delay))
    delay = Math.min(delay * 1.5, 2000)
  }
  return false
}

/** Upload a resume as a new session named *name* (the server auto-names it
 * from the file when omitted). 409 when another session uses that name.
 * With *parseeFile* it is a Parsee session: *file* is the RecruiterResume and
 * *parseeFile* the ParseeResume (both .docx). */
export async function uploadFile(file: File, name?: string, parseeFile?: File): Promise<UploadResponse> {
  const fd = new FormData()
  fd.append('file', file)
  if (name !== undefined) fd.append('name', name)
  if (parseeFile) fd.append('parsee_file', parseeFile)
  const res = await fetch(`${BASE}/upload`, { method: 'POST', body: fd })
  if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`)
  return res.json()
}

export function addPlaceholder(data: PlaceholderCreate): Promise<PlaceholderResponse> {
  return request('/placeholder', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export function removePlaceholder(
  sessionId: string,
  key: string,
  doc: DocKind = 'resume',
): Promise<{ ok: boolean }> {
  return request(`/placeholder/${sessionId}/${key}?doc=${doc}`, { method: 'DELETE' })
}

export function updatePlaceholderType(
  sessionId: string,
  key: string,
  newType: 'tailor' | 'sensitive',
  doc: DocKind = 'resume',
): Promise<PlaceholderResponse> {
  return request(`/placeholder/${sessionId}/${key}/type?new_type=${newType}&doc=${doc}`, {
    method: 'PATCH',
  })
}

export function renamePlaceholder(
  sessionId: string,
  key: string,
  newKey: string,
  doc: DocKind = 'resume',
): Promise<PlaceholderResponse> {
  return request(
    `/placeholder/${sessionId}/${encodeURIComponent(key)}/rename?new_key=${encodeURIComponent(newKey)}&doc=${doc}`,
    { method: 'PATCH' },
  )
}

export function resizePlaceholder(
  sessionId: string,
  key: string,
  startOffset: number,
  endOffset: number,
  doc: DocKind = 'resume',
): Promise<PlaceholderResponse> {
  return request(
    `/placeholder/${sessionId}/${encodeURIComponent(key)}/resize?doc=${doc}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ start_offset: startOffset, end_offset: endOffset }),
    },
  )
}

export function reorderPlaceholders(
  sessionId: string,
  orderedKeys: string[],
  doc: DocKind = 'resume',
): Promise<{ ok: boolean }> {
  return request(`/placeholder/${sessionId}/reorder?doc=${doc}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ordered_keys: orderedKeys }),
  })
}

export function tailorResume(data: TailorRequest): Promise<RunStartResponse> {
  return request('/tailor', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export function retryTailor(
  sessionId: string,
  outputId: string,
  timezone?: string,
  additionalInstructions?: string,
  finalInstructions?: string,
  retryModel?: string,
): Promise<RunStartResponse> {
  return request('/retry', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      session_id: sessionId,
      output_id: outputId,
      timezone: timezone ?? null,
      additional_instructions: additionalInstructions ?? '',
      final_instructions: finalInstructions ?? '',
      retry_model: retryModel || null,
    }),
  })
}

export function listSessions(): Promise<SessionSummary[]> {
  return request('/sessions')
}

export function getSession(sessionId: string): Promise<SessionDetail> {
  return request(`/sessions/${sessionId}`)
}

export function updateSessionStarred(sessionId: string, starred: boolean): Promise<{ ok: boolean }> {
  return request(`/sessions/${sessionId}/starred`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ starred }),
  })
}

/** Replace *doc*'s file with an edited copy (same format), keeping its
 * placeholders where they can be carried over. */
export async function replaceDocumentFile(
  sessionId: string,
  doc: DocKind,
  file: File,
): Promise<ReplaceReport> {
  const fd = new FormData()
  fd.append('file', file)
  const res = await fetch(`${BASE}/sessions/${sessionId}/replace-file?doc=${doc}`, {
    method: 'POST',
    body: fd,
  })
  if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`)
  return res.json()
}

/** Restore the version before the last replace. */
export function undoReplaceFile(sessionId: string, doc: DocKind): Promise<{ ok: boolean; revision: number }> {
  return request(`/sessions/${sessionId}/replace-file/undo?doc=${doc}`, { method: 'POST' })
}

/** Hide the last replace's summary. */
export function dismissReplaceReport(sessionId: string, doc: DocKind): Promise<{ ok: boolean }> {
  return request(`/sessions/${sessionId}/replace-file/report?doc=${doc}`, { method: 'DELETE' })
}

/** Attach a detached placeholder to new text. */
export function reattachPlaceholder(
  sessionId: string,
  key: string,
  doc: DocKind,
  span: { selected_text: string; start_offset: number; end_offset: number },
): Promise<PlaceholderResponse> {
  return request(`/placeholder/${sessionId}/${encodeURIComponent(key)}/reattach?doc=${doc}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(span),
  })
}

/** Drop a detached placeholder for good. */
export function discardDetachedPlaceholder(sessionId: string, key: string, doc: DocKind): Promise<{ ok: boolean }> {
  return request(`/placeholder/${sessionId}/${encodeURIComponent(key)}/detached?doc=${doc}`, {
    method: 'DELETE',
  })
}

/** Saved cover letters, most recently updated first. */
export function listSavedCoverLetters(): Promise<SavedCoverLetter[]> {
  return request('/documents?kind=cover_letter')
}

/** Use a saved cover letter in this session. */
export function linkCoverLetter(sessionId: string, documentId: string): Promise<CoverLetterUploadResponse> {
  return request(`/sessions/${sessionId}/cover-letter/link`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ document_id: documentId }),
  })
}

/** Rename a saved cover letter. 409 when another one uses the name. */
export function renameSavedDocument(documentId: string, name: string): Promise<{ ok: boolean; name: string }> {
  return request(`/documents/${documentId}/name`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  })
}

/** Delete a saved cover letter. 409 while a session uses it. */
export function deleteSavedDocument(documentId: string): Promise<{ ok: boolean }> {
  return request(`/documents/${documentId}`, { method: 'DELETE' })
}

/** Rename a session. 409 when another session uses the name. */
export function renameSession(sessionId: string, name: string): Promise<{ ok: boolean; name: string }> {
  return request(`/sessions/${sessionId}/name`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  })
}

export function updateSessionAcc(sessionId: string, acc: string): Promise<{ ok: boolean }> {
  return request(`/sessions/${sessionId}/acc`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ acc }),
  })
}

export function updateSessionAdditionalInstructions(
  sessionId: string,
  additionalInstructions: string,
): Promise<{ ok: boolean }> {
  return request(`/sessions/${sessionId}/additional-instructions`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ additional_instructions: additionalInstructions }),
  })
}

export function updateSessionClInstructions(
  sessionId: string,
  clInstructions: string,
): Promise<{ ok: boolean }> {
  return request(`/sessions/${sessionId}/cl-instructions`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ cl_instructions: clInstructions }),
  })
}

export function updateSessionAutoGenerateCoverLetter(
  sessionId: string,
  autoGenerateCoverLetter: boolean,
): Promise<{ ok: boolean }> {
  return request(`/sessions/${sessionId}/auto-generate-cover-letter`, {
    method: 'PATCH',
    keepalive: true,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ auto_generate_cover_letter: autoGenerateCoverLetter }),
  })
}

export function updateSessionModelPrefs(
  sessionId: string,
  modelPrefs: ModelPrefs,
): Promise<{ ok: boolean }> {
  return request(`/sessions/${sessionId}/model-prefs`, {
    method: 'PATCH',
    keepalive: true,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model_prefs: modelPrefs }),
  })
}

export function updatePlaceholderValue(
  sessionId: string,
  key: string,
  value: string,
  doc: DocKind = 'resume',
): Promise<PlaceholderResponse> {
  return request(`/placeholder/${sessionId}/${key}/value?doc=${doc}`, {
    method: 'PATCH',
    keepalive: true,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value }),
  })
}

export function deleteSession(sessionId: string): Promise<{ ok: boolean }> {
  return request(`/sessions/${sessionId}`, { method: 'DELETE' })
}

export function deleteAllSessions(): Promise<{ ok: boolean }> {
  return request('/sessions/all', { method: 'DELETE' })
}

export function fetchModels(): Promise<ModelsResponse> {
  return request('/models')
}

/* ── cover letter ───────────────────────────────────────────────── */

export async function uploadCoverLetter(
  sessionId: string,
  file: File,
): Promise<CoverLetterUploadResponse> {
  const fd = new FormData()
  fd.append('session_id', sessionId)
  fd.append('file', file)
  const res = await fetch(`${BASE}/cover-letter/upload`, { method: 'POST', body: fd })
  if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`)
  return res.json()
}

export function removeCoverLetter(sessionId: string): Promise<{ ok: boolean }> {
  return request(`/cover-letter/${sessionId}`, { method: 'DELETE' })
}

export interface CoverLetterGenerateOptions {
  pages?: number | null
  timezone?: string
  /** '' = the resume output's model. */
  model?: string
  /** '' = same as the letter model. */
  retryModel?: string
  /** The letter's own instructions (the resume's boxes are not sent). */
  clInstructions?: string
}

export function generateCoverLetter(
  sessionId: string,
  outputId: string,
  opts: CoverLetterGenerateOptions = {},
): Promise<RunStartResponse> {
  return request('/cover-letter/generate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      session_id: sessionId,
      output_id: outputId,
      pages: opts.pages ?? null,
      timezone: opts.timezone ?? null,
      model: opts.model || null,
      retry_model: opts.retryModel || null,
      cl_instructions: opts.clInstructions ?? '',
    }),
  })
}

export interface ParseeAutoPlaceResponse {
  placed: string[]     // mirror keys placed in the ParseeResume
  not_found: string[]  // RecruiterResume keys with no match
  removed: number      // ParseeResume placeholders deleted first
}

/** Replace every ParseeResume placeholder with mirrors of the RecruiterResume's,
 * placed approximately by text (Parsee sessions). */
export function autoPlaceParsee(sessionId: string): Promise<ParseeAutoPlaceResponse> {
  return request('/parsee/auto-place', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sessionId }),
  })
}

/** Remake the ParseeResume of resume output *outputId* (Parsee sessions). */
export function regenerateParsee(
  sessionId: string,
  outputId: string,
  opts: { timezone?: string; additionalInstructions?: string; finalInstructions?: string } = {},
): Promise<RunStartResponse> {
  return request('/parsee/regenerate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      session_id: sessionId,
      output_id: outputId,
      timezone: opts.timezone ?? null,
      additional_instructions: opts.additionalInstructions ?? '',
      final_instructions: opts.finalInstructions ?? '',
    }),
  })
}

export function fetchVoiceGuideStatus(): Promise<VoiceGuideStatus> {
  return request('/cover-letter/voice-guide')
}

export function getRun<T>(runId: string): Promise<RunStatusResponse<T>> {
  return request(`/runs/${runId}`, { cache: 'no-store' })
}

export function cancelRun(runId: string): Promise<RunStatusResponse> {
  return request(`/runs/${runId}/cancel`, { method: 'POST' })
}

/** The session's in-flight run (to re-attach after reload / session switch). */
export function getActiveRun(sessionId: string): Promise<RunStatusResponse | null> {
  return request(`/sessions/${sessionId}/active-run`, { cache: 'no-store' })
}
