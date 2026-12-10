import { defineStore } from 'pinia'
import { computed, ref, watch, type Ref } from 'vue'
import type {
  TailorResponse,
  ModelsResponse,
  ModelInfo,
  CoverLetterResponse,
  ParseeResult,
  RunKind,
  RunStartResponse,
  ModelPrefs,
  VoiceGuideStatus,
} from '../api/client'
import {
  tailorResume as apiTailor,
  retryTailor as apiRetry,
  fetchModels as apiFetchModels,
  updateSessionAcc as apiUpdateAcc,
  updateSessionAdditionalInstructions as apiUpdateInstructions,
  updateSessionClInstructions as apiUpdateClInstructions,
  updateSessionAutoGenerateCoverLetter as apiUpdateAutoGenCl,
  updateSessionModelPrefs as apiUpdateModelPrefs,
  fetchVoiceGuideStatus as apiFetchVoiceGuide,
  generateCoverLetter as apiGenerateCl,
  getRun as apiGetRun,
  cancelRun as apiCancelRun,
  getActiveRun as apiGetActiveRun,
  regenerateParsee as apiRegenerateParsee,
} from '../api/client'
import { userTimezone } from '../utils/reservedKeys'
import { showFlash } from '../utils/flash'
import { useSessionStore } from './session'

/** Default page target for both the resume and the cover letter. */
// KNOB pages.default: webapp page target for resume AND cover letter (null = no limit); CLI --pages has no default
const DEFAULT_PAGES = 1

// KNOB moddeg.default: webapp default rewrite level
const DEFAULT_MODDEG = 'low'
// KNOB faux.default: webapp default for the Faux checkbox
const DEFAULT_FAUX = false
// KNOB ui.quick_label.default: Quick label checkbox starts on
const DEFAULT_QUICK_LABEL = true
// KNOB ui.auto_cover_letter.default: Auto-generate cover letter after each resume output
const DEFAULT_AUTO_GEN_CL = true
// KNOB-MIRROR ui.auto_cover_letter.default: Parsee sessions start with it off
const DEFAULT_AUTO_GEN_CL_PARSEE = false

/** The Auto-Generate Cover Letter default for the open session's type. */
function defaultAutoGenCl(): boolean {
  return useSessionStore().isParseeSession ? DEFAULT_AUTO_GEN_CL_PARSEE : DEFAULT_AUTO_GEN_CL
}

/** Delay after the last keystroke before ACC / Additional Instructions are saved. */
// KNOB ui.autosave.debounce: delay before ACC / Additional Instructions are saved to the session
const SAVE_DEBOUNCE_MS = 1000

/** How long a failed tailor / retry stays visible in the flash toast. */
// KNOB-MIRROR ui.toast.durations: tailor / retry failure toast duration
const ERROR_FLASH_MS = 8000

/** How often an active run's status is polled. */
// KNOB ui.run_poll: poll interval for background runs, and how many failed polls in a row count as "lost"
const RUN_POLL_MS = 750
const RUN_POLL_MAX_FAILURES = 10

/** Cancelled runs are watched (slowly) until their thread exits, to report
 * an LLM reply that arrived and was ignored. */
// KNOB ui.ignored_reply_notice: watch interval / max watch time for cancelled runs, and how long the 'reply ignored' popup stays
const CANCELLED_WATCH_MS = 2000
const CANCELLED_WATCH_MAX_MS = 15 * 60 * 1000
const IGNORED_NOTICE_MS = 8000

const RUN_KIND_LABEL: Record<RunKind, string> = {
  tailor: 'tailor',
  retry: 'retry',
  cover_letter: 'cover-letter',
  parsee: 'ParseeResume',
}

export type SessionResetMode = 'defaults' | 'session'

/** Popup next to the mute button: a cancelled run's reply came back and was dropped. */
export interface IgnoredReplyNotice {
  /** Bumped per notice so the popup re-animates for back-to-back events. */
  key: number
  text: string
  detail: string
}

/** A tailor / retry / cover-letter run the UI is currently following. */
export interface ActiveRun {
  id: string
  kind: RunKind
  sessionId: string
  stage: string
  /** Date.now() when the run started (server elapsed time on re-attach). */
  startedAt: number
}

/** How a followed run ended, from the caller's point of view. */
type RunOutcome<T> =
  | { status: 'succeeded'; result: T }
  /** Cancelled (here or on the server), or no longer followed (session switch). */
  | { status: 'dropped' }

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

export const usePipelineStore = defineStore('pipeline', () => {
  /* ── config ─────────────────────────────────────────────────────── */
  /** Available models with their pricing tier (from GET /models). */
  const models = ref<ModelInfo[]>([])
  const defaultModel = ref<string>('')
  const model = ref<string>('')
  /** Resume page-fit edits + posting declutter. '' = same as `model`. */
  const retryModel = ref<string>('')
  /** Cover-letter model. '' = the resume output's model. */
  const clModel = ref<string>('')
  /** Cover-letter page-fit edits. '' = same as the letter model. */
  const clRetryModel = ref<string>('')
  const moddeg = ref<string>(DEFAULT_MODDEG)
  const faux = ref(DEFAULT_FAUX)
  /** Resume page target. Defaults to 1; clear the box to disable. */
  const pages = ref<number | null>(DEFAULT_PAGES)
  const jobPosting = ref('')
  const acc = ref('')
  /** Saved on the session, same as ACC. Sent with resume calls only. */
  const additionalInstructions = ref('')
  /** The cover letter's own instructions, saved on the session. Sent with
   * cover-letter calls only (the resume boxes are not). */
  const clInstructions = ref('')
  /** Whether a personal cover-letter voice guide exists (GET /cover-letter/voice-guide). */
  const voiceGuide = ref<VoiceGuideStatus | null>(null)
  /** Run-only instructions: live browser state, never written to the session,
   * cleared on session switch / reset. Appended last to every LLM prompt. */
  const finalInstructions = ref('')

  /* ── pipeline state ─────────────────────────────────────────────── */
  /* ── ui prefs ───────────────────────────────────────────────────── */
  const quickLabel = ref(DEFAULT_QUICK_LABEL)
  const completionSoundsMuted = ref(false)
  const playingCompletionSounds = new Set<HTMLAudioElement>()

  function toggleCompletionSounds() {
    completionSoundsMuted.value = !completionSoundsMuted.value
    if (!completionSoundsMuted.value) return
    for (const sound of playingCompletionSounds) sound.pause()
    playingCompletionSounds.clear()
  }

  function playCompletionSound(filename: string) {
    if (completionSoundsMuted.value) return
    const sound = new Audio(`${import.meta.env.BASE_URL}${filename}`)
    playingCompletionSounds.add(sound)
    const releaseSound = () => playingCompletionSounds.delete(sound)
    sound.addEventListener('ended', releaseSound, { once: true })
    sound.addEventListener('error', releaseSound, { once: true })
    void sound.play().catch(releaseSound)
  }

  /* ── pipeline state ─────────────────────────────────────────────── */
  /** The one run this tab follows. Clearing it (cancel, session switch)
   * makes every in-flight poll for that run drop its reply. */
  const activeRun = ref<ActiveRun | null>(null)
  const isTailoring = computed(() => activeRun.value?.kind === 'tailor')
  const isRetrying = computed(() => activeRun.value?.kind === 'retry')
  const isGeneratingCl = computed(() => activeRun.value?.kind === 'cover_letter')
  const isRegeneratingParsee = computed(() => activeRun.value?.kind === 'parsee')
  const isRunning = computed(() => activeRun.value !== null)
  /** Ticks once a second while a run is active, for the elapsed-time label. */
  const now = ref(Date.now())
  let _tick: ReturnType<typeof setInterval> | null = null
  watch(isRunning, (running) => {
    if (running && !_tick) {
      now.value = Date.now()
      _tick = setInterval(() => { now.value = Date.now() }, 1000)
    } else if (!running && _tick) {
      clearInterval(_tick)
      _tick = null
    }
  })
  /** e.g. "0:42" since the active run started. */
  const runElapsed = computed(() => {
    if (!activeRun.value) return ''
    const s = Math.max(0, Math.floor((now.value - activeRun.value.startedAt) / 1000))
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
  })
  const latestOutput = ref<TailorResponse | null>(null)
  const error = ref<string | null>(null)

  /* ── cover-letter pipeline state ────────────────────────────────── */
  /** Auto-Generate-CoverLetter checkbox: start CL generation after every RO. */
  const autoGenCl = ref(DEFAULT_AUTO_GEN_CL)
  /** CoverLetter-Page-Constraints (docx/tex uploads only; txt has no pages). Defaults to 1. */
  const clPages = ref<number | null>(DEFAULT_PAGES)
  const latestClOutput = ref<CoverLetterResponse | null>(null)
  const clError = ref<string | null>(null)

  /* ── actions ────────────────────────────────────────────────────── */

  /* ── persist ACC and additional instructions (debounced 1 s) ──── */
  /** Debounced save of one session text box (ACC, Additional Instructions).
   * Edits remember the session they were typed in, so a flush after a
   * session switch still writes to the right session; `flush()` runs on
   * blur and before every switch, `flushOnPageHide()` when the tab closes,
   * and `replace()` sets the box from a load/reset without saving. */
  function sessionTextSaver(
    source: Ref<string>,
    label: string,
    save: (sessionId: string, value: string) => Promise<unknown>,
    beacon: (sessionId: string, value: string) => { url: string; body: unknown },
  ) {
    let timer: ReturnType<typeof setTimeout> | null = null
    type PendingText = { sessionId: string; value: string; failed?: boolean }
    const pending = ref<PendingText | null>(null)
    const inFlight = ref(new Map<string, Promise<boolean>>())
    // Include the debounce window, and keep each document session's requests
    // separate so a late response cannot clear another session's indicator.
    const state = computed(() => {
      const sid = useSessionStore().sessionId
      if (!sid) return 'idle'
      if (inFlight.value.has(sid)) return 'saving'
      if (pending.value?.sessionId !== sid) return 'idle'
      return pending.value.failed ? 'error' : 'saving'
    })
    let replacing = false

    watch(source, (value) => {
      if (replacing) return
      const sessionId = useSessionStore().sessionId
      if (!sessionId) return
      pending.value = { sessionId, value }
      if (timer) clearTimeout(timer)
      timer = setTimeout(() => { void flush() }, SAVE_DEBOUNCE_MS)
    }, { flush: 'sync' })

    function takePending() {
      if (timer) {
        clearTimeout(timer)
        timer = null
      }
      const p = pending.value
      pending.value = null
      return p
    }

    /** Write pending text and wait for writes already underway. */
    async function flush() {
      const p = takePending()
      if (p) void persist(p, () => save(p.sessionId, p.value))
      await Promise.all(inFlight.value.values())
    }

    function persist(p: PendingText, send: () => Promise<unknown>) {
      async function write() {
        try {
          await send()
          return true
        } catch (err) {
          console.error(`Could not save ${label}`, err)
          return false
        }
      }
      // Keep a delayed edit from overwriting a newer edit or reset.
      const previous = inFlight.value.get(p.sessionId)
      const saving = (previous ? previous.then(write) : write()).then((saved) => {
        if (inFlight.value.get(p.sessionId) === saving) {
          inFlight.value.delete(p.sessionId)
          if (!saved && !pending.value) pending.value = { ...p, failed: true }
        }
        return saved
      })
      inFlight.value.set(p.sessionId, saving)
      return saving
    }

    function flushOnPageHide() {
      const p = takePending()
      if (!p) return
      const { url, body } = beacon(p.sessionId, p.value)
      void persist(p, async () => {
        const response = await fetch(url, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
          keepalive: true,
        })
        if (!response.ok) throw new Error(`Save failed (${response.status})`)
      })
    }

    function replace(value: string) {
      replacing = true
      source.value = value
      replacing = false
    }

    function clear(sessionId: string) {
      replace('')
      if (pending.value?.sessionId === sessionId) takePending()
      const p = { sessionId, value: '' }
      return persist(p, () => save(p.sessionId, p.value))
    }

    return { clear, flush, flushOnPageHide, replace, state }
  }

  const accSaver = sessionTextSaver(acc, 'ACC', apiUpdateAcc, (sid, value) => ({
    url: `/api/sessions/${sid}/acc`,
    body: { acc: value },
  }))
  const instructionsSaver = sessionTextSaver(
    additionalInstructions,
    'additional instructions',
    apiUpdateInstructions,
    (sid, value) => ({
      url: `/api/sessions/${sid}/additional-instructions`,
      body: { additional_instructions: value },
    }),
  )

  const clInstructionsSaver = sessionTextSaver(
    clInstructions,
    'cover-letter instructions',
    apiUpdateClInstructions,
    (sid, value) => ({
      url: `/api/sessions/${sid}/cl-instructions`,
      body: { cl_instructions: value },
    }),
  )

  /** Await session text, sensitive values and preferences (blur, and
   * before session switch / home so the last keystrokes aren't lost). */
  async function flushSessionText() {
    await Promise.all([
      accSaver.flush(), instructionsSaver.flush(), clInstructionsSaver.flush(),
      useSessionStore().flushPlaceholderValues(),
      ..._preferenceSaves.values(),
    ])
  }

  if (typeof window !== 'undefined') {
    window.addEventListener('pagehide', () => {
      accSaver.flushOnPageHide()
      instructionsSaver.flushOnPageHide()
      clInstructionsSaver.flushOnPageHide()
    })
  }

  /** Set the boxes from a session load or reset without scheduling a save. */
  const replaceAcc = accSaver.replace
  const replaceAdditionalInstructions = instructionsSaver.replace
  const replaceClInstructions = clInstructionsSaver.replace

  /* ── preferences, remembered per session ────────────────────────── */
  let _applyingPrefs = false
  const _preferenceSaves = new Map<string, Promise<void>>()

  /** Set the four pickers from a session's saved choices without saving
   * them back. A session with no saved choice keeps the current picker. */
  function applyModelPrefs(prefs: ModelPrefs) {
    const known = (k: string | undefined): k is string =>
      k !== undefined && (k === '' || models.value.some((m) => m.key === k))
    _applyingPrefs = true
    try {
      if (known(prefs.resume)) model.value = prefs.resume || defaultModel.value
      if (known(prefs.resume_retry)) retryModel.value = prefs.resume_retry
      if (known(prefs.cl)) clModel.value = prefs.cl
      if (known(prefs.cl_retry)) clRetryModel.value = prefs.cl_retry
    } finally {
      _applyingPrefs = false
    }
  }

  function saveSessionPreference(sessionId: string, save: () => Promise<unknown>) {
    // A slower earlier PATCH must not overwrite a newer choice or reset.
    const previous = _preferenceSaves.get(sessionId) ?? Promise.resolve()
    const saving = previous.then(save)
    const settled = saving.then(() => {}, () => {})
    _preferenceSaves.set(sessionId, settled)
    void settled.then(() => {
      if (_preferenceSaves.get(sessionId) === settled) _preferenceSaves.delete(sessionId)
    })
    return saving
  }

  function saveModelPrefs(sessionId: string, prefs: ModelPrefs) {
    return saveSessionPreference(sessionId, () => apiUpdateModelPrefs(sessionId, prefs))
  }

  function applyAutoGenCl(value = defaultAutoGenCl()) {
    autoGenCl.value = value
  }

  function saveAutoGenCl(sessionId: string, value: boolean) {
    applyAutoGenCl(value)
    return saveSessionPreference(sessionId, () => apiUpdateAutoGenCl(sessionId, value))
  }

  function setAutoGenCl(value: boolean) {
    const sessionId = useSessionStore().sessionId
    if (!sessionId) return
    void saveAutoGenCl(sessionId, value).catch(() => {
      showFlash('Could not save Auto-Generate Cover Letter.', 'error')
    })
  }

  // flush 'sync' so applyModelPrefs' flag covers exactly its own writes.
  watch(
    [model, retryModel, clModel, clRetryModel],
    ([resume, resumeRetry, cl, clRetry]) => {
      if (_applyingPrefs) return
      const sessionId = useSessionStore().sessionId
      if (!sessionId) return
      void saveModelPrefs(sessionId, {
        resume,
        resume_retry: resumeRetry,
        cl,
        cl_retry: clRetry,
      }).catch((err) => console.error('Could not save model choices', err))
    },
    { flush: 'sync' },
  )

  async function resetSessionSettings(mode: SessionResetMode) {
    const sessionId = useSessionStore().sessionId
    if (!sessionId) return

    jobPosting.value = ''
    finalInstructions.value = ''
    moddeg.value = DEFAULT_MODDEG
    faux.value = DEFAULT_FAUX
    const instructionsCleared = clInstructionsSaver.clear(sessionId)

    if (mode === 'session') {
      clearDisplayedOutputs()
      if (!(await instructionsCleared)) {
        showFlash('Could not clear Cover Letter Instructions. Try resetting again.', 'error')
      }
      return
    }

    pages.value = DEFAULT_PAGES
    quickLabel.value = DEFAULT_QUICK_LABEL
    clPages.value = DEFAULT_PAGES
    const defaults = { resume: '', resume_retry: '', cl: '', cl_retry: '' }
    applyModelPrefs(defaults)
    const [modelsSaved, autoGenSaved, cleared] = await Promise.all([
      saveModelPrefs(sessionId, defaults).then(() => true, () => false),
      saveAutoGenCl(sessionId, defaultAutoGenCl()).then(() => true, () => false),
      instructionsCleared,
    ])
    if (!modelsSaved || !autoGenSaved || !cleared) {
      showFlash('Could not save all session defaults. Try applying Default settings again.', 'error')
    }
  }

  async function loadVoiceGuide() {
    try {
      voiceGuide.value = await apiFetchVoiceGuide()
    } catch {
      voiceGuide.value = null
    }
  }

  async function loadModels() {
    try {
      const res: ModelsResponse = await apiFetchModels()
      models.value = res.models
      defaultModel.value = res.default_model
      if (!model.value) {
        _applyingPrefs = true
        model.value = res.default_model
        _applyingPrefs = false
      }
    } catch {
      /* backend not reachable — leave empty; session.bootstrap() waits for
       * /health before calling this, so this is only hit on a real failure */
    }
  }

  /* ── background runs ─────────────────────────────────────────────── */

  /** Follow run *id* until it ends. Returns 'dropped' as soon as this tab
   * stops following it (Cancel, session switch, or a newer run): any reply
   * for a run that is no longer `activeRun` is ignored. Throws on failure. */
  async function _follow<T>(id: string): Promise<RunOutcome<T>> {
    const following = () => activeRun.value?.id === id
    let failures = 0
    while (true) {
      await sleep(RUN_POLL_MS)
      if (!following()) return { status: 'dropped' }
      let st
      try {
        st = await apiGetRun<T>(id)
        failures = 0
      } catch (e: unknown) {
        if (!following()) return { status: 'dropped' }
        const msg = e instanceof Error ? e.message : String(e)
        // 404: the server forgot the run (restart / --reload).
        if (msg.startsWith('404') || ++failures >= RUN_POLL_MAX_FAILURES) {
          activeRun.value = null
          throw new Error(
            'Lost track of the run (the API server may have restarted). ' +
            'Check the session history or run it again.',
          )
        }
        continue
      }
      if (!following()) return { status: 'dropped' }
      activeRun.value = { ...activeRun.value!, stage: st.stage }
      if (st.status === 'succeeded') {
        activeRun.value = null
        return { status: 'succeeded', result: st.result as T }
      }
      if (st.status === 'cancelled') {
        activeRun.value = null
        return { status: 'dropped' }
      }
      if (st.status === 'failed') {
        activeRun.value = null
        throw new Error(`${st.error_code ?? 500}: ${st.error ?? 'Run failed'}`)
      }
    }
  }

  /** Start a run via *start* and follow it to the end. */
  async function _run<T>(
    kind: RunKind,
    sessionId: string,
    start: () => Promise<RunStartResponse>,
  ): Promise<RunOutcome<T>> {
    // Claim the slot before the request so double clicks can't start two.
    const pendingId = `pending-${Date.now()}`
    activeRun.value = { id: pendingId, kind, sessionId, stage: 'Starting', startedAt: Date.now() }
    let started: RunStartResponse | null
    try {
      started = await useSessionStore().withSavedPlaceholderValues(sessionId, () =>
        activeRun.value?.id === pendingId ? start() : Promise.resolve(null),
      )
    } catch (e) {
      if (activeRun.value?.id !== pendingId) return { status: 'dropped' }
      activeRun.value = null
      throw e
    }
    if (!started) return { status: 'dropped' }
    if (activeRun.value?.id !== pendingId) {
      // Cancelled (or session switched) while the start request was in flight.
      void _sendCancel(started.run_id).then((late) => {
        if (!late) void _watchCancelled(started.run_id, kind)
      })
      return { status: 'dropped' }
    }
    activeRun.value = { ...activeRun.value, id: started.run_id }
    return _follow<T>(started.run_id)
  }

  /** Tell the server to cancel *runId*; retries a few times. Returns
   * whether the run had already saved its result (`late`). */
  async function _sendCancel(runId: string): Promise<boolean> {
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const res = await apiCancelRun(runId)
        return res.late
      } catch (e: unknown) {
        const msg = e instanceof Error ? e.message : String(e)
        if (msg.startsWith('404')) return false
        await sleep(500 * (attempt + 1))
      }
    }
    console.error('Could not reach the server to cancel run', runId)
    return false
  }

  /* ── "cancelled reply ignored" popup ──────────────────────────────── */
  const ignoredNotice = ref<IgnoredReplyNotice | null>(null)
  let _noticeTimer: ReturnType<typeof setTimeout> | null = null
  let _noticeKey = 0

  function dismissIgnoredNotice() {
    if (_noticeTimer) clearTimeout(_noticeTimer)
    _noticeTimer = null
    ignoredNotice.value = null
  }

  function _showIgnoredNotice(kind: RunKind, replies: number, stage: string) {
    const what = RUN_KIND_LABEL[kind]
    ignoredNotice.value = {
      key: ++_noticeKey,
      text: replies > 1
        ? `Cancelled ${what}: ${replies} LLM replies arrived and were ignored`
        : `Cancelled ${what}: its LLM reply arrived and was ignored`,
      detail:
        `Last step before stopping: ${stage}. Nothing was saved; the provider ` +
        'still bills the call. Click to dismiss.',
    }
    if (_noticeTimer) clearTimeout(_noticeTimer)
    _noticeTimer = setTimeout(dismissIgnoredNotice, IGNORED_NOTICE_MS)
  }

  /** Keep an eye on a cancelled run until its thread exits (its in-flight
   * LLM call returns), then report whether a reply was thrown away. Runs in
   * the background, independent of the session currently open. */
  async function _watchCancelled(runId: string, kind: RunKind) {
    const deadline = Date.now() + CANCELLED_WATCH_MAX_MS
    while (Date.now() < deadline) {
      await sleep(CANCELLED_WATCH_MS)
      let st
      try {
        st = await apiGetRun(runId)
      } catch (e: unknown) {
        const msg = e instanceof Error ? e.message : String(e)
        if (msg.startsWith('404')) return // server restarted: nothing to report
        continue
      }
      if (!st.settled) continue
      if (st.status === 'cancelled' && st.ignored_replies > 0) {
        _showIgnoredNotice(kind, st.ignored_replies, st.stage)
      }
      return
    }
  }

  /** Cancel the followed run. The UI frees up at once; the server drops the
   * run's result when it comes back (credits already spent are not refunded). */
  async function cancelRun() {
    const run = activeRun.value
    if (!run) return
    activeRun.value = null
    if (run.id.startsWith('pending-')) return // _run cancels it once the id arrives
    const late = await _sendCancel(run.id)
    if (!late) void _watchCancelled(run.id, run.kind)
    if (late) {
      showFlash(
        'The run had already finished; its result was saved to the session ' +
        'history but is not shown.',
        'warning',
        ERROR_FLASH_MS,
      )
    } else {
      showFlash('Cancelled. Edit away and run again when ready.', 'info')
    }
  }

  /** Stop following the current run without cancelling it (session switch):
   * it keeps going on the server and saves to its own session. */
  function detachRun() {
    activeRun.value = null
  }

  /** Re-attach to *sessionId*'s in-flight run (after reload or switching
   * back), so its Cancel button and result show up again. */
  async function reattachRun(sessionId: string) {
    if (activeRun.value) return
    let st
    try {
      st = await apiGetActiveRun(sessionId)
    } catch {
      return
    }
    if (!st || activeRun.value || useSessionStore().sessionId !== sessionId) return
    activeRun.value = {
      id: st.run_id,
      kind: st.kind,
      sessionId,
      stage: st.stage,
      startedAt: Date.now() - st.elapsed_s * 1000,
    }
    if (st.kind === 'cover_letter') {
      await _finishCoverLetter(_follow<CoverLetterResponse>(st.run_id))
    } else if (st.kind === 'parsee') {
      await _finishParsee(_follow<ParseeResult>(st.run_id), null)
    } else {
      await _finishResume(_follow<TailorResponse>(st.run_id))
    }
  }

  async function _finishResume(outcome: Promise<RunOutcome<TailorResponse>>) {
    let ok = false
    try {
      const res = await outcome
      if (res.status === 'succeeded') {
        latestOutput.value = res.result
        ok = true
      }
    } catch (e: unknown) {
      error.value = e instanceof Error ? e.message : String(e)
      showFlash(error.value, 'error', ERROR_FLASH_MS)
    }
    if (ok) await _afterResumeOutput()
  }

  async function _finishCoverLetter(outcome: Promise<RunOutcome<CoverLetterResponse>>) {
    const session = useSessionStore()
    try {
      const res = await outcome
      if (res.status === 'succeeded') {
        latestClOutput.value = res.result
        playCompletionSound('samsung_nofitication.mp3')
        await session.refreshCoverLetter().catch(() => {})
      }
    } catch (e: unknown) {
      clError.value = e instanceof Error ? e.message : String(e)
    }
  }

  async function tailor() {
    const session = useSessionStore()
    const sessionId = session.sessionId
    if (!sessionId || activeRun.value) return // one run at a time
    error.value = null
    // Every field is captured now: edits made while the run works only
    // affect the next run.
    const body = {
      session_id: sessionId,
      job_posting: jobPosting.value,
      acc: acc.value,
      additional_instructions: additionalInstructions.value,
      final_instructions: finalInstructions.value,
      model: model.value || undefined,
      retry_model: retryModel.value || undefined,
      moddeg: moddeg.value,
      faux: faux.value,
      pages: pages.value,
      timezone: userTimezone(),
    }
    await _finishResume(_run<TailorResponse>('tailor', sessionId, () => apiTailor(body)))
  }

  async function retry() {
    const session = useSessionStore()
    const sessionId = session.sessionId
    if (!sessionId || !latestOutput.value || activeRun.value) return
    error.value = null
    const outputId = latestOutput.value.output_id
    const tz = userTimezone()
    const addl = additionalInstructions.value
    const fin = finalInstructions.value
    const rModel = retryModel.value
    await _finishResume(_run<TailorResponse>('retry', sessionId, () =>
      apiRetry(sessionId, outputId, tz, addl, fin, rModel),
    ))
  }

  /** Every fresh resume output makes an existing CL stale; with the
   * Auto-Generate checkbox on, a new CL run starts immediately. */
  async function _afterResumeOutput() {
    if (latestOutput.value && !latestOutput.value.render_error) {
      playCompletionSound('iphone_notification.mp3')
    }
    if (latestClOutput.value) {
      latestClOutput.value = { ...latestClOutput.value, stale: true }
    }
    const session = useSessionStore()
    await session.refreshCoverLetter().catch(() => {})
    if (autoGenCl.value) {
      await generateCoverLetter()
    }
  }

  /** Apply a regenerated ParseeResume to the output it belongs to (when it
   * is the one shown; *outputId* null = whichever is shown). */
  async function _finishParsee(outcome: Promise<RunOutcome<ParseeResult>>, outputId: string | null) {
    try {
      const res = await outcome
      if (res.status !== 'succeeded') return
      const out = latestOutput.value
      if (out && (outputId === null || out.output_id === outputId)) {
        latestOutput.value = { ...out, parsee: res.result }
      }
      if (res.result.status === 'ok') {
        showFlash('ParseeResume regenerated.', 'info')
      } else {
        showFlash(`ParseeResume failed again: ${res.result.error ?? 'unknown error'}`, 'error', ERROR_FLASH_MS)
      }
    } catch (e: unknown) {
      showFlash(e instanceof Error ? e.message : String(e), 'error', ERROR_FLASH_MS)
    }
  }

  /** Remake the shown output's ParseeResume (Parsee sessions). */
  async function regenerateParsee() {
    const sessionId = useSessionStore().sessionId
    const out = latestOutput.value
    if (!sessionId || !out || activeRun.value) return
    const opts = {
      timezone: userTimezone(),
      additionalInstructions: additionalInstructions.value,
      finalInstructions: finalInstructions.value,
    }
    await _finishParsee(
      _run<ParseeResult>('parsee', sessionId, () => apiRegenerateParsee(sessionId, out.output_id, opts)),
      out.output_id,
    )
  }

  async function generateCoverLetter() {
    const session = useSessionStore()
    const sessionId = session.sessionId
    if (!sessionId || !latestOutput.value) return
    if (activeRun.value) return // one run at a time (resume and CL are exclusive)
    if (latestOutput.value.render_error) return
    clError.value = null
    // Page constraints only apply to paged CL uploads (docx/tex) — the
    // freeform fallback and txt uploads have no pages.
    const clFmt = session.coverLetter?.uploaded ? session.coverLetter.file_format : 'txt'
    const effPages = clFmt === 'docx' || clFmt === 'tex' ? clPages.value : null
    const outputId = latestOutput.value.output_id
    // Captured now: edits made while the run works only affect the next run.
    const opts = {
      pages: effPages,
      timezone: userTimezone(),
      model: clModel.value,
      retryModel: clRetryModel.value,
      clInstructions: clInstructions.value,
    }
    await _finishCoverLetter(_run<CoverLetterResponse>('cover_letter', sessionId, () =>
      apiGenerateCl(sessionId, outputId, opts),
    ))
  }

  function clearDisplayedOutputs() {
    latestOutput.value = null
    latestClOutput.value = null
    error.value = null
    clError.value = null
  }

  function reset() {
    // Session switch / home: stop following, but let the run finish and save
    // to its own session (re-attached if you come back while it runs).
    detachRun()
    clearDisplayedOutputs()
    jobPosting.value = ''
    replaceAcc('')
    replaceAdditionalInstructions('')
    replaceClInstructions('')
    finalInstructions.value = ''
    clPages.value = DEFAULT_PAGES
    applyAutoGenCl()
  }

  return {
    models,
    defaultModel,
    model,
    retryModel,
    clModel,
    clRetryModel,
    applyModelPrefs,
    clInstructions,
    replaceClInstructions,
    voiceGuide,
    loadVoiceGuide,
    moddeg,
    faux,
    pages,
    jobPosting,
    acc,
    accSaveState: accSaver.state,
    additionalInstructions,
    additionalInstructionsSaveState: instructionsSaver.state,
    finalInstructions,
    replaceAcc,
    replaceAdditionalInstructions,
    flushSessionText,
    quickLabel,
    completionSoundsMuted,
    toggleCompletionSounds,
    activeRun,
    isRunning,
    runElapsed,
    isTailoring,
    isRetrying,
    cancelRun,
    reattachRun,
    ignoredNotice,
    dismissIgnoredNotice,
    latestOutput,
    error,
    autoGenCl,
    applyAutoGenCl,
    setAutoGenCl,
    clPages,
    isGeneratingCl,
    isRegeneratingParsee,
    regenerateParsee,
    latestClOutput,
    clError,
    generateCoverLetter,
    loadModels,
    tailor,
    retry,
    resetSessionSettings,
    reset,
  }
})
