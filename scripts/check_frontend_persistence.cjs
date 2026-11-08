// Focused, offline store regression check. No API server or personal data.
// Run with Node 22+: node --test scripts/check_frontend_persistence.cjs
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { createRequire } = require('node:module')

const frontend = path.resolve(__dirname, '../frontend/resumate-webapp')
const frontendRequire = createRequire(path.join(frontend, 'package.json'))
const ts = frontendRequire('typescript')
const { createPinia, disposePinia } = frontendRequire('pinia')
const { nextTick } = frontendRequire('vue')

function setup(t) {
  t.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const requests = []
  const listeners = new Map()
  const oldFetch = global.fetch
  const oldWindow = global.window
  global.window = { addEventListener: (event, callback) => {
    listeners.set(event, [...(listeners.get(event) ?? []), callback])
  } }
  global.fetch = (url, options = {}) => new Promise((resolve) => {
    requests.push({ url, options, body: options.body ? JSON.parse(options.body) : null,
      reply: (data = {}, status = 200) => resolve({
        ok: status < 400, status,
        json: async () => data,
        text: async () => JSON.stringify(data),
      }),
    })
  })

  // Load the actual TypeScript stores with their installed Vue/Pinia runtime.
  // Only Vite's BASE_URL constant is supplied by this offline harness.
  const modules = new Map()
  function load(file) {
    if (modules.has(file)) return modules.get(file).exports
    const source = fs.readFileSync(file, 'utf8').replaceAll('import.meta.env.BASE_URL', "'/'")
    const js = ts.transpileModule(source, { compilerOptions: {
      target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS,
    } }).outputText
    const module = { exports: {} }
    modules.set(file, module)
    const localRequire = (name) => name.startsWith('.')
      ? load(path.resolve(path.dirname(file), `${name}.ts`)) : frontendRequire(name)
    new Function('require', 'module', 'exports', js)(localRequire, module, module.exports)
    return module.exports
  }

  const pinia = createPinia()
  const { useSessionStore } = load(path.join(frontend, 'src/stores/session.ts'))
  const { usePipelineStore } = load(path.join(frontend, 'src/stores/pipeline.ts'))
  const session = useSessionStore(pinia)
  const pipeline = usePipelineStore(pinia)
  session.sessionId = 'synthetic-session'
  session.placeholders = { contact: {
    key: 'contact', type: 'sensitive', value: 'original', selected_text: 'original',
    start_offset: 0, end_offset: 8,
  } }
  pipeline.jobPosting = 'Synthetic role'
  pipeline.autoGenCl = false
  pipeline.completionSoundsMuted = true
  t.after(() => {
    disposePinia(pinia)
    global.fetch = oldFetch
    global.window = oldWindow
  })
  const settle = async () => { await nextTick(); await new Promise(setImmediate) }
  return { requests, session, pipeline, settle,
    pagehide: () => { for (const fn of listeners.get('pagehide') ?? []) fn() },
  }
}

test('rapid edit then Tailor saves before start and holds later edits behind its snapshot', async (t) => {
  const { requests, session, pipeline, settle } = setup(t)
  session.updatePlaceholderValue('contact', 'at click')
  const running = pipeline.tailor()
  await pipeline.tailor() // the pending slot also blocks a double click
  assert.equal(requests.length, 1)
  assert.match(requests[0].url, /placeholder\/.*\/value/)
  assert.equal(requests[0].body.value, 'at click')

  session.updatePlaceholderValue('contact', 'after click')
  pipeline.jobPosting = 'Changed later'
  t.mock.timers.tick(600)
  await settle()
  assert.equal(requests.length, 1)
  requests[0].reply()
  await settle()
  assert.equal(requests[1].url, '/api/tailor')
  assert.equal(requests[1].body.job_posting, 'Synthetic role')
  assert.equal(requests.length, 2)

  // Cancel during the start request: retain the existing late-cancel behavior.
  await pipeline.cancelRun()
  requests[1].reply({ run_id: 'synthetic-run' })
  await settle()
  const laterSave = requests.find((r) => r.body?.value === 'after click')
  assert.ok(laterSave)
  laterSave.reply()
  const cancellation = requests.find((r) => r.url.endsWith('/cancel'))
  assert.ok(cancellation)
  cancellation.reply({ late: true })
  await running
  await session.flushPlaceholderValues()
  assert.equal(pipeline.activeRun, null)
})

test('navigation flush waits for in-flight and pending saves in order', async (t) => {
  const { requests, session, pipeline, settle } = setup(t)
  session.updatePlaceholderValue('contact', 'first')
  t.mock.timers.tick(600)
  session.updatePlaceholderValue('contact', 'latest')
  let done = false
  const flushing = pipeline.flushSessionText().then(() => { done = true })
  await settle()
  assert.equal(requests.length, 1)
  assert.equal(done, false)
  requests[0].reply()
  await settle()
  assert.equal(requests[1].body.value, 'latest')
  assert.equal(done, false)
  requests[1].reply()
  await flushing
  assert.equal(done, true)
})

test('cancel during the save barrier never starts an LLM run', async (t) => {
  const { requests, session, pipeline, settle } = setup(t)
  session.updatePlaceholderValue('contact', 'pending')
  const running = pipeline.tailor()
  await pipeline.cancelRun()
  requests[0].reply()
  await running
  await settle()
  assert.equal(requests.length, 1)
  assert.equal(pipeline.error, null)
  assert.equal(pipeline.activeRun, null)
})

test('failed value save blocks the run and remains available to retry', async (t) => {
  const { requests, session, pipeline } = setup(t)
  session.updatePlaceholderValue('contact', 'retry me')
  const failed = pipeline.tailor()
  requests[0].reply({ detail: 'synthetic save failure' }, 503)
  await failed
  assert.match(pipeline.error, /503/)
  assert.equal(requests.length, 1)

  const retry = pipeline.tailor()
  await pipeline.cancelRun()
  assert.equal(requests[1].body.value, 'retry me')
  requests[1].reply()
  await retry
  assert.equal(requests.length, 2)
})

test('pagehide dispatches a pending value with keepalive to its original session', async (t) => {
  const { requests, session, pagehide } = setup(t)
  session.updatePlaceholderValue('contact', 'close tab')
  session.sessionId = 'another-session'
  pagehide()
  assert.equal(requests.length, 1)
  assert.match(requests[0].url, /synthetic-session/)
  assert.equal(requests[0].options.keepalive, true)
  assert.equal(requests[0].body.value, 'close tab')
  requests[0].reply()
  await session.flushPlaceholderValues('synthetic-session')
})

test('rapid model changes persist in order and navigation waits for them', async (t) => {
  const { requests, pipeline, settle } = setup(t)
  pipeline.model = 'first-model'
  pipeline.model = 'latest-model'
  let done = false
  const flushing = pipeline.flushSessionText().then(() => { done = true })
  await settle()
  assert.equal(requests.length, 1)
  assert.equal(requests[0].body.model_prefs.resume, 'first-model')
  assert.equal(requests[0].options.keepalive, true)
  requests[0].reply()
  await settle()
  assert.equal(requests[1].body.model_prefs.resume, 'latest-model')
  assert.equal(done, false)
  requests[1].reply()
  await flushing
  assert.equal(done, true)
})

test('renaming immediately after typing saves the value before changing its key', async (t) => {
  const { requests, session, settle } = setup(t)
  session.updatePlaceholderValue('contact', 'preserve through rename')
  const renaming = session.renamePlaceholder('contact', 'contact_new')
  assert.equal(requests.length, 1)
  assert.match(requests[0].url, /\/value/)
  requests[0].reply()
  await settle()
  assert.match(requests[1].url, /\/rename/)
  requests[1].reply({ ...session.placeholders.contact, key: 'contact_new' })
  await renaming
  t.mock.timers.tick(600)
  await settle()
  assert.equal(requests.length, 2)
  assert.equal(session.placeholders.contact_new.value, 'preserve through rename')
  assert.equal(session.placeholders.contact, undefined)
})
