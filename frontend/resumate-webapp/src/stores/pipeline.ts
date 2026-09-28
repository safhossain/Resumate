import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import type { TailorResponse, ModelsResponse, ModelInfo, CoverLetterResponse } from '../api/client'
import {
  tailorResume as apiTailor,
  retryTailor as apiRetry,
  fetchModels as apiFetchModels,
  updateSessionAcc as apiUpdateAcc,
  generateCoverLetter as apiGenerateCl,
} from '../api/client'
import { userTimezone } from '../utils/reservedKeys'
import { showFlash } from '../utils/flash'
import { useSessionStore } from './session'

export const usePipelineStore = defineStore('pipeline', () => {
  /* ── config ─────────────────────────────────────────────────────── */
  /** Available models with their pricing tier (from GET /models). */
  const models = ref<ModelInfo[]>([])
  const defaultModel = ref<string>('')
  const model = ref<string>('')
  const moddeg = ref<string>('low')
  const faux = ref(false)
  const pages = ref<number | null>(null)
  const jobPosting = ref('')
  const acc = ref('')

  /* ── pipeline state ─────────────────────────────────────────────── */
  /* ── ui prefs ───────────────────────────────────────────────────── */
  const quickLabel = ref(true)

  /* ── pipeline state ─────────────────────────────────────────────── */
  const isTailoring = ref(false)
  const isRetrying = ref(false)
  const latestOutput = ref<TailorResponse | null>(null)
  const error = ref<string | null>(null)

  /* ── cover-letter pipeline state ────────────────────────────────── */
  /** Auto-Generate-CoverLetter checkbox: start CL generation after every RO. */
  const autoGenCl = ref(true)
  /** CoverLetter-Page-Constraints (docx/tex uploads only; txt has no pages). */
  const clPages = ref<number | null>(null)
  const isGeneratingCl = ref(false)
  const latestClOutput = ref<CoverLetterResponse | null>(null)
  const clError = ref<string | null>(null)

  /* ── actions ────────────────────────────────────────────────────── */

  /* ── persist ACC to session on change (debounced 1 s) ──────────── */
  let _accSaveTimer: ReturnType<typeof setTimeout> | null = null
  watch(acc, (value) => {
    const session = useSessionStore()
    if (!session.sessionId) return
    if (_accSaveTimer) clearTimeout(_accSaveTimer)
    _accSaveTimer = setTimeout(() => {
      apiUpdateAcc(session.sessionId!, value).catch(() => { /* silent */ })
    }, 1000)
  })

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
        model: model.value || undefined,
        moddeg: moddeg.value,
        faux: faux.value,
        pages: pages.value,
        timezone: userTimezone(),
      })
      ok = true
    } catch (e: unknown) {
      error.value = e instanceof Error ? e.message : String(e)
      showFlash(error.value, 'error', 8000)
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
      )
      ok = true
    } catch (e: unknown) {
      error.value = e instanceof Error ? e.message : String(e)
      showFlash(error.value, 'error', 8000)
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
    latestClOutput.value = null
    clError.value = null
    clPages.value = null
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
