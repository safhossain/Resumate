import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import type { TailorResponse, ModelsResponse, ModelInfo, CoverLetterResponse } from '../api/client'
import {
  tailorResume as apiTailor,
  retryTailor as apiRetry,
  fetchModels as apiFetchModels,
  updateSessionAcc as apiUpdateAcc,
  updateSessionAdditionalInstructions as apiUpdateInstructions,
  generateCoverLetter as apiGenerateCl,
} from '../api/client'
import { userTimezone } from '../utils/reservedKeys'
import { showFlash } from '../utils/flash'
import { useSessionStore } from './session'

/** Default page target for both the resume and the cover letter. */
// KNOB pages.default: webapp page target for resume AND cover letter (null = no limit); CLI --pages has no default
const DEFAULT_PAGES = 1

/** Delay after the last keystroke before ACC / Additional Instructions are saved. */
// KNOB ui.autosave.debounce: delay before ACC / Additional Instructions are saved to the session
const SAVE_DEBOUNCE_MS = 1000

/** How long a failed tailor / retry stays visible in the flash toast. */
// KNOB-MIRROR ui.toast.durations: tailor / retry failure toast duration
const ERROR_FLASH_MS = 8000

export const usePipelineStore = defineStore('pipeline', () => {
  /* ── config ─────────────────────────────────────────────────────── */
  /** Available models with their pricing tier (from GET /models). */
  const models = ref<ModelInfo[]>([])
  const defaultModel = ref<string>('')
  const model = ref<string>('')
  // KNOB moddeg.default: webapp default rewrite level
  const moddeg = ref<string>('low')
  // KNOB faux.default: webapp default for the Faux checkbox
  const faux = ref(false)
  /** Resume page target. Defaults to 1; clear the box to disable. */
  const pages = ref<number | null>(DEFAULT_PAGES)
  const jobPosting = ref('')
  const acc = ref('')
  /** Saved on the session, same as ACC. Sent with resume and cover-letter calls. */
  const additionalInstructions = ref('')
  /** Run-only instructions: live browser state, never written to the session,
   * cleared on session switch / reset. Appended last to every LLM prompt. */
  const finalInstructions = ref('')

  /* ── pipeline state ─────────────────────────────────────────────── */
  /* ── ui prefs ───────────────────────────────────────────────────── */
  // KNOB ui.quick_label.default: Quick label checkbox starts on
  const quickLabel = ref(true)

  /* ── pipeline state ─────────────────────────────────────────────── */
  const isTailoring = ref(false)
  const isRetrying = ref(false)
  const latestOutput = ref<TailorResponse | null>(null)
  const error = ref<string | null>(null)

  /* ── cover-letter pipeline state ────────────────────────────────── */
  /** Auto-Generate-CoverLetter checkbox: start CL generation after every RO. */
  // KNOB ui.auto_cover_letter.default: Auto-generate cover letter after each resume output
  const autoGenCl = ref(true)
  /** CoverLetter-Page-Constraints (docx/tex uploads only; txt has no pages). Defaults to 1. */
  const clPages = ref<number | null>(DEFAULT_PAGES)
  const isGeneratingCl = ref(false)
  const latestClOutput = ref<CoverLetterResponse | null>(null)
  const clError = ref<string | null>(null)

  /* ── actions ────────────────────────────────────────────────────── */

  /* ── persist ACC and additional instructions (debounced 1 s) ──── */
  let _accSaveTimer: ReturnType<typeof setTimeout> | null = null
  watch(acc, (value) => {
    const session = useSessionStore()
    if (!session.sessionId) return
    if (_accSaveTimer) clearTimeout(_accSaveTimer)
    _accSaveTimer = setTimeout(() => {
      apiUpdateAcc(session.sessionId!, value).catch(() => { /* silent */ })
    }, SAVE_DEBOUNCE_MS)
  })

  let _instrSaveTimer: ReturnType<typeof setTimeout> | null = null
  let _instrPending: { sessionId: string; value: string } | null = null
  /** Bumped by load/reset. One watch flush consumes every bump, so a
   * programmatic replace cannot swallow the next edit. */
  let _instrApplyGen = 0
  let _instrSeenGen = 0

  watch(additionalInstructions, (value) => {
    if (_instrSeenGen !== _instrApplyGen) {
      _instrSeenGen = _instrApplyGen
      return
    }
    const sessionId = useSessionStore().sessionId
    if (!sessionId) return
    _instrPending = { sessionId, value }
    if (_instrSaveTimer) clearTimeout(_instrSaveTimer)
    _instrSaveTimer = setTimeout(() => {
      void flushAdditionalInstructions()
    }, SAVE_DEBOUNCE_MS)
  })

  /** Write any not-yet-saved instructions to the session they were typed in. */
  async function flushAdditionalInstructions() {
    if (_instrSaveTimer) {
      clearTimeout(_instrSaveTimer)
      _instrSaveTimer = null
    }
    const pending = _instrPending
    _instrPending = null
    if (!pending) return
    try {
      await apiUpdateInstructions(pending.sessionId, pending.value)
    } catch (err) {
      if (!_instrPending) _instrPending = pending
      console.error('Could not save additional instructions', err)
    }
  }

  if (typeof window !== 'undefined') {
    window.addEventListener('pagehide', () => {
      const pending = _instrPending
      if (!pending) return
      if (_instrSaveTimer) clearTimeout(_instrSaveTimer)
      _instrSaveTimer = null
      _instrPending = null
      fetch(`/api/sessions/${pending.sessionId}/additional-instructions`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ additional_instructions: pending.value }),
        keepalive: true,
      }).catch(() => { /* page is going away */ })
    })
  }

  /** Replace the box from session load or reset without scheduling a save. */
  function replaceAdditionalInstructions(value: string) {
    if (additionalInstructions.value === value) return
    _instrApplyGen++
    additionalInstructions.value = value
  }

  async function loadModels() {
    try {
      const res: ModelsResponse = await apiFetchModels()
      models.value = res.models
      defaultModel.value = res.default_model
      if (!model.value) model.value = res.default_model
    } catch {
      /* backend not reachable — leave empty; session.bootstrap() waits for
       * /health before calling this, so this is only hit on a real failure */
    }
  }

  async function tailor() {
    const session = useSessionStore()
    if (!session.sessionId) return
    if (isGeneratingCl.value) return // two-way blocking with CL generation
    error.value = null
    isTailoring.value = true
    let ok = false
    try {
      latestOutput.value = await apiTailor({
        session_id: session.sessionId,
        job_posting: jobPosting.value,
        acc: acc.value,
        additional_instructions: additionalInstructions.value,
        final_instructions: finalInstructions.value,
        model: model.value || undefined,
        moddeg: moddeg.value,
        faux: faux.value,
        pages: pages.value,
        timezone: userTimezone(),
      })
      ok = true
    } catch (e: unknown) {
      error.value = e instanceof Error ? e.message : String(e)
      showFlash(error.value, 'error', ERROR_FLASH_MS)
    } finally {
      isTailoring.value = false
    }
    if (ok) await _afterResumeOutput()
  }

  async function retry() {
    const session = useSessionStore()
    if (!session.sessionId || !latestOutput.value) return
    if (isGeneratingCl.value) return // two-way blocking with CL generation
    error.value = null
    isRetrying.value = true
    let ok = false
    try {
      latestOutput.value = await apiRetry(
        session.sessionId,
        latestOutput.value.output_id,
        userTimezone(),
        additionalInstructions.value,
        finalInstructions.value,
      )
      ok = true
    } catch (e: unknown) {
      error.value = e instanceof Error ? e.message : String(e)
      showFlash(error.value, 'error', ERROR_FLASH_MS)
    } finally {
      isRetrying.value = false
    }
    if (ok) await _afterResumeOutput()
  }

  /** Every fresh resume output makes an existing CL stale; with the
   * Auto-Generate checkbox on, a new CL run starts immediately. */
  async function _afterResumeOutput() {
    if (latestClOutput.value) {
      latestClOutput.value = { ...latestClOutput.value, stale: true }
    }
    const session = useSessionStore()
    await session.refreshCoverLetter().catch(() => {})
    if (autoGenCl.value) {
      await generateCoverLetter()
    }
  }

  async function generateCoverLetter() {
    const session = useSessionStore()
    if (!session.sessionId || !latestOutput.value) return
    if (isTailoring.value || isRetrying.value || isGeneratingCl.value) return
    if (latestOutput.value.render_error) return
    clError.value = null
    isGeneratingCl.value = true
    try {
      // Page constraints only apply to paged CL uploads (docx/tex) — the
      // freeform fallback and txt uploads have no pages.
      const clFmt = session.coverLetter?.uploaded ? session.coverLetter.file_format : 'txt'
      const effPages = clFmt === 'docx' || clFmt === 'tex' ? clPages.value : null
      latestClOutput.value = await apiGenerateCl(
        session.sessionId,
        latestOutput.value.output_id,
        effPages,
        userTimezone(),
        additionalInstructions.value,
        finalInstructions.value,
      )
      await session.refreshCoverLetter().catch(() => {})
    } catch (e: unknown) {
      clError.value = e instanceof Error ? e.message : String(e)
    } finally {
      isGeneratingCl.value = false
    }
  }

  function reset() {
    latestOutput.value = null
    error.value = null
    jobPosting.value = ''
    acc.value = ''
    replaceAdditionalInstructions('')
    finalInstructions.value = ''
    latestClOutput.value = null
    clError.value = null
    clPages.value = DEFAULT_PAGES
  }

  return {
    models,
    defaultModel,
    model,
    moddeg,
    faux,
    pages,
    jobPosting,
    acc,
    additionalInstructions,
    finalInstructions,
    replaceAdditionalInstructions,
    flushAdditionalInstructions,
    quickLabel,
    isTailoring,
    isRetrying,
    latestOutput,
    error,
    autoGenCl,
    clPages,
    isGeneratingCl,
    latestClOutput,
    clError,
    generateCoverLetter,
    loadModels,
    tailor,
    retry,
    reset,
  }
})
