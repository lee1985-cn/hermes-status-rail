// Offline regression test for the desktop half's shell-dependent pane chrome
// (0.8.8+) and register-failure retry / re-register disposal (0.8.9):
// `collapsible` / `dock` follow the shell, a late or runtime `data-shell`
// change re-registers the pane, a classic shell never marks the pane
// collapsible, and a throwing register does not latch the pane chrome or kill
// the rest of the plugin. Pure Node — no browser, no gateway: the three bare
// imports of desktop/plugin.js are rewritten to local stubs in a temp dir.
//
// Run: node --test tests/desktop_shell.test.mjs

import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { after, test } from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'

const PLUGIN_SRC = fileURLToPath(new URL('../desktop/plugin.js', import.meta.url))

const tempDirs = []
after(() => {
  for (const dir of tempDirs) rmSync(dir, { recursive: true, force: true })
})

let loadCount = 0

/** Load desktop/plugin.js against stub modules, with a fake DOM shell + ctx. */
async function loadPlugin({ shell, cachedName = '艾玛', failPane = 0, restImpl, disposersSink } = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'rail-shell-test-'))
  tempDirs.push(dir)
  writeFileSync(join(dir, 'sdk-stub.mjs'), `
    const mkAtom = value => {
      let current = value
      const listeners = new Set()
      return {
        get: () => current,
        set: next => { current = next; listeners.forEach(fn => fn(current)) },
        listen: fn => { listeners.add(fn); return () => listeners.delete(fn) },
        subscribe: fn => { listeners.add(fn); return () => listeners.delete(fn) }
      }
    }
    export const atom = mkAtom
    export const useValue = sub => (sub && typeof sub.get === 'function' ? sub.get() : null)
    export const haptic = () => {}
    export const host = { state: {}, onEvent: () => () => {} }
    export const ROUTES_AREA = 'routes'
    export const SIDEBAR_NAV_AREA = 'sidebar.nav'
  `)
  writeFileSync(join(dir, 'react-stub.mjs'), `
    export const useEffect = (fn, deps) => {
      const runner = globalThis.__railTestEffect
      if (typeof runner === 'function') runner(fn, deps)
    }
    export const useRef = value => ({ current: value })
    export const useState = value => {
      const queue = globalThis.__railTestState
      const initial = Array.isArray(queue) && queue.length ? queue.shift() : value
      const sink = globalThis.__railTestCalls
      return [initial, next => {
        if (Array.isArray(sink)) sink.push({ initial: value, next })
      }]
    }
  `)
  writeFileSync(join(dir, 'jsx-stub.mjs'), `
    export const jsx = (type, props) => ({ type, props })
    export const jsxs = (type, props) => ({ type, props })
  `)
  const source = readFileSync(PLUGIN_SRC, 'utf8')
    .replace("from '@hermes/plugin-sdk'", "from './sdk-stub.mjs'")
    .replace("from 'react'", "from './react-stub.mjs'")
    .replace("from 'react/jsx-runtime'", "from './jsx-stub.mjs'")
  const entry = join(dir, 'plugin.mjs')
  writeFileSync(entry, source)

  const observers = []
  globalThis.MutationObserver = class {
    constructor(cb) { this.cb = cb; this.target = null; this.options = null; this.disconnected = false; observers.push(this) }
    observe(target, options) { this.target = target; this.options = options }
    disconnect() { this.disconnected = true }
  }
  if (shell === undefined) {
    delete globalThis.document
  } else {
    globalThis.document = { documentElement: { dataset: shell === null ? {} : { shell } } }
  }

  const mod = await import(`${pathToFileURL(entry).href}?v=${++loadCount}`)
  const paneCalls = []
  const paneAttempts = []
  const allCalls = []
  const failNextPane = { count: failPane }
  const disposers = disposersSink || []
  const intervals = []
  const stoppedIntervals = []
  const eventsStopped = []
  const eventHandlers = []
  const state = { rest: restImpl || (() => Promise.resolve({ available: false })) }
  const ctx = {
    storage: { get: () => cachedName, set: () => {} },
    register: c => {
      allCalls.push(c)
      if (c && c.id === 'pane') {
        paneAttempts.push(c)
        if (failNextPane.count > 0) {
          failNextPane.count -= 1
          throw new Error('unknown dock target')
        }
        paneCalls.push(c)
      }
      return () => {}
    },
    setInterval: fn => {
      intervals.push(fn)
      const index = intervals.length - 1
      return () => { stoppedIntervals.push(index) }
    },
    onEvent: (_topic, fn) => {
      eventHandlers.push(fn)
      eventsStopped.push('sub')
      return () => { eventsStopped.push('unsub') }
    },
    onDispose: fn => { disposers.push(fn) },
    rest: (path, opts) => state.rest(path, opts),
    i18n: { register: () => {}, t: k => k }
  }
  const result = await mod.default.register(ctx)
  return { mod, ctx, dir, paneCalls, paneAttempts, allCalls, failNextPane, observers, disposers, intervals, stoppedIntervals, eventsStopped, eventHandlers, state, result }
}

const paneData = call => call.data

/** Depth-first search of a jsx-stub tree for the first element matching `match`. */
function findElement(node, match) {
  if (!node || typeof node !== 'object') return null
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = findElement(child, match)
      if (hit) return hit
    }
    return null
  }
  if (match(node)) return node
  return findElement(node.props && node.props.children, match)
}

/** Depth-first collect of every jsx-stub element matching `match`. */
function findAll(node, match, out = []) {
  if (!node || typeof node !== 'object') return out
  if (Array.isArray(node)) {
    for (const child of node) findAll(child, match, out)
    return out
  }
  if (match(node)) out.push(node)
  findAll(node.props && node.props.children, match, out)
  return out
}

/** Visible text of a jsx-stub tree (host elements only — never calls child components). */
function treeText(node) {
  if (node === null || node === undefined || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(treeText).join(' ')
  return treeText(node.props && node.props.children)
}

/** Render the rail's Context card from the current stub host state. */
function contextCard(paneCalls) {
  const rail = paneCalls.at(-1).render()
  const card = findElement(rail.type(rail.props), node => typeof node.type === 'function' && node.type.name === 'ContextCard')
  return card ? treeText(card.type(card.props)) : null
}

/** Find the Context card element and render it with optional prop overrides. */
function renderContextCard(paneCalls, overrides = {}) {
  const rail = paneCalls.at(-1).render()
  const card = findElement(rail.type(rail.props), node => typeof node.type === 'function' && node.type.name === 'ContextCard')
  if (!card) return { text: null, tree: null }
  const tree = card.type({ ...card.props, ...overrides })
  return { text: treeText(tree), tree }
}

test('portal shell: collapsible + docked into the Overview zone', async () => {
  const { paneCalls } = await loadPlugin({ shell: 'portal' })
  assert.ok(paneCalls.length >= 1)
  const data = paneData(paneCalls.at(-1))
  assert.equal(data.collapsible, true)
  assert.deepEqual(data.dock, { pane: 'portal-overview', pos: 'center', enforce: true })
  assert.equal(data.hideOnly, true)
  assert.equal(data.uncloseable, undefined)
  assert.equal(data.width, '280px')
  assert.equal(data.minWidth, '220px')
  assert.equal(data.maxWidth, '360px')
  assert.equal(typeof data.tabLead, 'function')
  assert.equal(paneCalls.at(-1).title, '艾玛')
})

test('classic shell: non-collapsible classic right sidebar', async () => {
  for (const shell of ['classic', '', null]) {
    const { paneCalls } = await loadPlugin({ shell })
    const data = paneData(paneCalls.at(-1))
    assert.equal(data.collapsible, false, `shell=${String(shell)}`)
    assert.deepEqual(data.dock, { pane: 'workspace', pos: 'right' }, `shell=${String(shell)}`)
  }
})

test('no DOM (SSR / Node): register does not throw and falls back to classic', async () => {
  const { paneCalls } = await loadPlugin({ shell: undefined })
  const data = paneData(paneCalls.at(-1))
  assert.equal(data.collapsible, false)
  assert.deepEqual(data.dock, { pane: 'workspace', pos: 'right' })
})

test('late or runtime data-shell change re-registers; dispose stops the watcher', async () => {
  // data-shell not written yet at register() time (empty dataset) → classic.
  const { paneCalls, observers, disposers } = await loadPlugin({ shell: null })
  assert.equal(paneData(paneCalls.at(-1)).collapsible, false)
  assert.equal(observers.length, 1)
  assert.equal(observers[0].target, globalThis.document.documentElement)
  assert.deepEqual(observers[0].options, { attributes: true, attributeFilter: ['data-shell'] })
  // The app writes data-shell="portal" later; the observer fires with the same title.
  globalThis.document.documentElement.dataset.shell = 'portal'
  observers[0].cb()
  const after = paneCalls.at(-1)
  assert.equal(paneCalls.length >= 2, true)
  assert.equal(paneData(after).collapsible, true)
  assert.deepEqual(paneData(after).dock, { pane: 'portal-overview', pos: 'center', enforce: true })
  assert.equal(after.title, '艾玛')
  // And switching back to classic flips it back.
  globalThis.document.documentElement.dataset.shell = 'classic'
  observers[0].cb()
  assert.equal(paneData(paneCalls.at(-1)).collapsible, false)
  assert.deepEqual(paneData(paneCalls.at(-1)).dock, { pane: 'workspace', pos: 'right' })
  // Dispose tears the watcher down and ignores any late mutation.
  assert.equal(disposers.length >= 1, true)
  disposers.forEach(fn => fn())
  assert.equal(observers[0].disconnected, true)
  const before = paneCalls.length
  globalThis.document.documentElement.dataset.shell = 'portal'
  observers[0].cb()
  assert.equal(paneCalls.length, before)
})

test('unchanged title + shell does not re-register', async () => {
  const { paneCalls, observers } = await loadPlugin({ shell: 'portal' })
  const before = paneCalls.length
  observers[0].cb() // same title, same shell → no-op
  assert.equal(paneCalls.length, before)
})

test('/state rename re-registers the title; a blank name keeps the last one', async () => {
  const { paneCalls, intervals, state, result } = await loadPlugin({ shell: 'portal', cachedName: '' })
  assert.equal(typeof result, 'function') // register returns its cleanup
  const before = paneCalls.length
  state.rest = () => Promise.resolve({ ui: { name: '小艾' } })
  intervals[0]()
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(paneCalls.length, before + 1)
  assert.equal(paneCalls.at(-1).title, '小艾')
  state.rest = () => Promise.resolve({ ui: { name: '   ' } })
  intervals[0]()
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(paneCalls.length, before + 1)
  assert.equal(paneCalls.at(-1).title, '小艾')
})

test('a failed first pane register does not kill the plugin and the poll retries', async () => {
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'en-US' }, configurable: true })
  const { paneCalls, paneAttempts, allCalls, observers, intervals } = await loadPlugin({ shell: 'portal', cachedName: '', failPane: 1 })
  await new Promise(resolve => setTimeout(resolve, 20))
  // The first setTitle threw: no pane yet, state not committed, but the rest
  // of the plugin (chip, poll, observer) still came up. The startup /state
  // poll then retried with the fallback title and succeeded.
  assert.equal(paneAttempts.length >= 2, true)
  assert.equal(paneCalls.length, 1)
  assert.equal(paneCalls[0].title, 'Assistant')
  assert.equal(allCalls.some(c => c.id === 'chip'), true)
  assert.equal(observers.length, 1)
  assert.equal(intervals.length, 1)
  assert.equal(paneData(paneCalls[0]).collapsible, true)
  assert.deepEqual(paneData(paneCalls[0]).dock, { pane: 'portal-overview', pos: 'center', enforce: true })
})

test('a failed runtime shell re-register is not latched and retries on the next poll', async () => {
  const { paneCalls, observers, intervals, state, failNextPane } = await loadPlugin({ shell: 'classic' })
  assert.equal(paneCalls.length, 1)
  assert.equal(paneData(paneCalls[0]).collapsible, false)
  // Shell flips to portal, but the host throws on this register.
  globalThis.document.documentElement.dataset.shell = 'portal'
  failNextPane.count = 1
  observers[0].cb()
  assert.equal(paneCalls.length, 1)
  // lastPortal was not committed, so a later poll with the same name retries.
  state.rest = path => Promise.resolve(path === '/state' ? { ui: { name: '艾玛' } } : { available: false })
  intervals[0]()
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(paneCalls.length, 2)
  assert.equal(paneData(paneCalls.at(-1)).collapsible, true)
  assert.deepEqual(paneData(paneCalls.at(-1)).dock, { pane: 'portal-overview', pos: 'center', enforce: true })
})

test('a second register on the same module disposes the previous instance', async () => {
  const { mod, ctx, paneCalls, observers, intervals, stoppedIntervals, eventsStopped, state } = await loadPlugin({ shell: 'classic' })
  assert.equal(observers.length, 1)
  await mod.default.register(ctx)
  assert.equal(observers.length, 2)
  assert.equal(observers[0].disconnected, true)
  assert.equal(stoppedIntervals.includes(0), true)
  assert.deepEqual(eventsStopped, ['sub', 'unsub', 'sub'])
  // The old watcher and old poll are inert after the second register, even
  // when the old poll sees the new shell (which would re-register if live).
  globalThis.document.documentElement.dataset.shell = 'portal'
  state.rest = path => Promise.resolve(path === '/state' ? { ui: { name: '艾玛' } } : { available: false })
  const before = paneCalls.length
  observers[0].cb()
  assert.equal(paneCalls.length, before)
  intervals[0]()
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(paneCalls.length, before)
  // The new instance still follows the shell.
  observers[1].cb()
  assert.equal(paneData(paneCalls.at(-1)).collapsible, true)
})

test('Context card shows the host compaction count and hides it when the field is absent', async () => {
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'zh-CN' }, configurable: true })
  const { dir, paneCalls } = await loadPlugin({ shell: 'portal' })
  // Same sdk-stub module instance the plugin imported: mutate its host state.
  const sdk = await import(pathToFileURL(join(dir, 'sdk-stub.mjs')).href)
  const usage = sdk.atom({ context_used: 900, context_max: 1000, total: 150000, compressions: 3 })
  sdk.host.state.focusedUsage = usage

  let text = contextCard(paneCalls)
  assert.ok(text, 'Context card renders when the shell exposes focusedUsage')
  assert.match(text, /累计 150k tokens/)
  assert.match(text, /压缩 3 次/)

  // 0 is a real reading (the host's own panel prints it too), not "no data".
  usage.set({ context_used: 900, context_max: 1000, total: 150000, compressions: 0 })
  assert.match(contextCard(paneCalls), /压缩 0 次/)

  // Older shell without the field → readout hidden, rest of the card intact.
  usage.set({ context_used: 900, context_max: 1000, total: 150000 })
  text = contextCard(paneCalls)
  assert.doesNotMatch(text, /压缩/)
  assert.match(text, /累计 150k tokens/)

  // null must not be coerced to 0 (the Number(null) === 0 trap).
  usage.set({ context_used: 900, context_max: 1000, total: 150000, compressions: null })
  assert.doesNotMatch(contextCard(paneCalls), /压缩/)

  // '' / negative / NaN / booleans / blank string / empty array are not
  // readings either — Number(true), Number(' ') and Number([]) would
  // otherwise paint "压缩 1 次" / "压缩 0 次".
  for (const bad of ['', ' ', -1, NaN, true, false, []]) {
    usage.set({ context_used: 900, context_max: 1000, total: 150000, compressions: bad })
    assert.doesNotMatch(contextCard(paneCalls), /压缩/, `compressions=${JSON.stringify(bad)}`)
  }

  // A non-blank numeric string is still a reading (Number('4') === 4).
  usage.set({ context_used: 900, context_max: 1000, total: 150000, compressions: '4' })
  assert.match(contextCard(paneCalls), /压缩 4 次/)

  // English copy: singular / plural.
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'en-US' }, configurable: true })
  usage.set({ context_used: 900, context_max: 1000, total: 150000, compressions: 1 })
  assert.match(contextCard(paneCalls), /1 compaction\b/)
  usage.set({ context_used: 900, context_max: 1000, total: 150000, compressions: 2 })
  assert.match(contextCard(paneCalls), /2 compactions\b/)
})

test('Context card counts compactions from /session-stats, host usage is only a fallback', async () => {
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'zh-CN' }, configurable: true })
  const { dir, paneCalls } = await loadPlugin({ shell: 'portal' })
  const sdk = await import(pathToFileURL(join(dir, 'sdk-stub.mjs')).href)
  const usage = sdk.atom({ context_used: 900, context_max: 1000, total: 150000 })
  sdk.host.state.focusedUsage = usage
  const stats = extra => ({
    available: true,
    session_id: 'local-x',
    turns: 2,
    steps: 7,
    started_at: 1000,
    ended_at: null,
    compressions: 3,
    compressions_source: 'log',
    ...extra
  })

  // Plugin count is authoritative even when the shell's usage has no counter.
  let card = renderContextCard(paneCalls, { stats: stats({}) })
  assert.match(card.text, /本对话压缩 3 次/)
  assert.doesNotMatch(card.text, /压缩 0 次/)

  // Max of the two: host 3 beats stats 1, stats 3 beats host 1.
  usage.set({ context_used: 900, context_max: 1000, total: 150000, compressions: 3 })
  card = renderContextCard(paneCalls, { stats: stats({ compressions: 1 }) })
  assert.match(card.text, /本对话压缩 3 次/)
  usage.set({ context_used: 900, context_max: 1000, total: 150000, compressions: 1 })
  card = renderContextCard(paneCalls, { stats: stats({ compressions: 3 }) })
  assert.match(card.text, /本对话压缩 3 次/)

  // 0 from the route is a real reading, not "no data".
  usage.set({ context_used: 900, context_max: 1000, total: 150000 })
  card = renderContextCard(paneCalls, { stats: stats({ compressions: 0 }) })
  assert.match(card.text, /本对话压缩 0 次/)

  // Numeric string from the route is still a reading.
  card = renderContextCard(paneCalls, { stats: stats({ compressions: '4' }) })
  assert.match(card.text, /本对话压缩 4 次/)

  // Summary-row fallback can undercount → labelled approximate, with a tooltip.
  card = renderContextCard(paneCalls, {
    stats: stats({ compressions: 2, compressions_source: 'summary' })
  })
  assert.match(card.text, /约 2 次压缩（可能少算）/)
  const approxSpan = findElement(card.tree, n => n.type === 'span' && treeText(n.props && n.props.children).includes('约 2 次压缩'))
  assert.ok(approxSpan, 'approx compaction span renders')
  assert.match(String(approxSpan.props.title), /估算|少算/)

  // Logs that start after the conversation did may have lost older compactions
  // to rotation → also labelled approximate.
  card = renderContextCard(paneCalls, {
    stats: stats({ compressions: 2, compressions_partial: true })
  })
  assert.match(card.text, /约 2 次压缩（可能少算）/)

  // Zero is never shown as an approximate count.
  card = renderContextCard(paneCalls, {
    stats: stats({ compressions: 0, compressions_partial: true })
  })
  assert.match(card.text, /本对话压缩 0 次/)
  assert.doesNotMatch(card.text, /约 0 次/)

  // A larger host reading wins over the approximate fallback → exact copy.
  usage.set({ context_used: 900, context_max: 1000, total: 150000, compressions: 5 })
  card = renderContextCard(paneCalls, {
    stats: stats({ compressions: 2, compressions_source: 'summary' })
  })
  assert.match(card.text, /本对话压缩 5 次/)
  assert.doesNotMatch(card.text, /可能少算/)

  // Old backend without compressions in /session-stats → host counter fallback.
  card = renderContextCard(paneCalls, {
    stats: stats({ compressions: undefined, compressions_source: undefined })
  })
  assert.match(card.text, /本对话压缩 5 次/)

  // No route data at all → host counter fallback.
  card = renderContextCard(paneCalls, { stats: null })
  assert.match(card.text, /本对话压缩 5 次/)

  // A route that could not measure anything (source "none") is not a 0 reading:
  // host fallback still wins, and with no host value the readout stays hidden.
  card = renderContextCard(paneCalls, {
    stats: stats({ compressions: 0, compressions_source: 'none' })
  })
  assert.match(card.text, /本对话压缩 5 次/)
  usage.set({ context_used: 900, context_max: 1000, total: 150000 })
  card = renderContextCard(paneCalls, {
    stats: stats({ compressions: 0, compressions_source: 'none' })
  })
  assert.doesNotMatch(card.text, /压缩/)
  usage.set({ context_used: 900, context_max: 1000, total: 150000, compressions: 5 })

  // Neither source carries a number → hidden (no fake 0).
  usage.set({ context_used: 900, context_max: 1000, total: 150000 })
  card = renderContextCard(paneCalls, { stats: null })
  assert.doesNotMatch(card.text, /压缩/)

  // show_session_stats off hides the session row but keeps the compaction count.
  card = renderContextCard(paneCalls, { stats: stats({}), showStats: false })
  assert.match(card.text, /本对话压缩 3 次/)
  assert.doesNotMatch(card.text, /2 轮|7 步/)

  // No usage payload at all (fresh draft) still shows the plugin's compaction
  // count on the empty-state row.
  card = renderContextCard(paneCalls, { stats: stats({}), usage: null })
  assert.match(card.text, /暂无数据/)
  assert.match(card.text, /本对话压缩 3 次/)

  // English copy: singular / plural / approximate.
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'en-US' }, configurable: true })
  card = renderContextCard(paneCalls, { stats: stats({ compressions: 1 }) })
  assert.match(card.text, /1 compaction in this chat/)
  card = renderContextCard(paneCalls, { stats: stats({ compressions: 3 }) })
  assert.match(card.text, /3 compactions in this chat/)
  card = renderContextCard(paneCalls, {
    stats: stats({ compressions: 2, compressions_source: 'summary' })
  })
  assert.match(card.text, /~2 compactions \(may undercount\)/)
})

test('rail polls /session-stats even when show_session_stats is off, but not when Context is hidden', async () => {
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'zh-CN' }, configurable: true })
  const restCalls = []
  const effectDeps = []
  const realSetInterval = globalThis.setInterval
  const realClearInterval = globalThis.clearInterval
  globalThis.setInterval = () => 0
  globalThis.clearInterval = () => {}
  globalThis.__railTestEffect = (fn, deps) => {
    effectDeps.push(deps)
    fn()
  }
  try {
    const { dir, paneCalls, intervals, state } = await loadPlugin({ shell: 'portal' })
    const sdk = await import(pathToFileURL(join(dir, 'sdk-stub.mjs')).href)
    sdk.host.state.focusedStoredSessionId = sdk.atom('local-abc')
    sdk.host.state.focusedUsage = sdk.atom({ context_used: 10, context_max: 100, total: 5 })
    const now = new Date().toISOString()
    state.rest = path => {
      restCalls.push(path)
      if (path === '/state') {
        return Promise.resolve({
          updated: now,
          state: 'idle',
          history: [],
          ui: { name: '艾玛', language: 'zh', show: { stats: false, context: true } }
        })
      }
      if (path.startsWith('/session-stats')) {
        return Promise.resolve({
          available: true,
          session_id: 'local-abc',
          turns: 1,
          steps: 1,
          compressions: 4,
          compressions_source: 'log'
        })
      }
      return Promise.resolve({ available: false })
    }
    intervals[0]()
    await new Promise(resolve => setTimeout(resolve, 20))

    // show.stats=false: the session row is hidden, but the compaction count
    // still needs /session-stats, so the poll must keep running.
    restCalls.length = 0
    let rail = paneCalls.at(-1).render()
    rail.type(rail.props)
    await new Promise(resolve => setTimeout(resolve, 10))
    assert.ok(
      restCalls.some(p => p === '/session-stats?session_id=local-abc'),
      'polls /session-stats with the stored id even when show.stats is false'
    )
    // The poll effect must re-arm when the focused session or showContext changes.
    assert.ok(
      effectDeps.some(
        deps => Array.isArray(deps) && deps.length === 2 && deps[0] === 'local-abc' && deps[1] === true
      ),
      'poll effect deps are [storedSid, showContext]'
    )

    // show.context=false: the Context card is gone, so the poll must stop.
    state.rest = path => {
      restCalls.push(path)
      if (path === '/state') {
        return Promise.resolve({
          updated: now,
          state: 'idle',
          history: [],
          ui: { name: '艾玛', language: 'zh', show: { stats: true, context: false } }
        })
      }
      return Promise.resolve({ available: false })
    }
    intervals[0]()
    await new Promise(resolve => setTimeout(resolve, 20))
    restCalls.length = 0
    rail = paneCalls.at(-1).render()
    rail.type(rail.props)
    await new Promise(resolve => setTimeout(resolve, 10))
    assert.ok(
      !restCalls.some(p => p.startsWith('/session-stats')),
      'does not poll /session-stats when the Context card is hidden'
    )
  } finally {
    delete globalThis.__railTestEffect
    globalThis.setInterval = realSetInterval
    globalThis.clearInterval = realClearInterval
  }
})

test('Context card total row wraps on narrow rails', async () => {
  const { dir, paneCalls } = await loadPlugin({ shell: 'portal' })
  const sdk = await import(pathToFileURL(join(dir, 'sdk-stub.mjs')).href)
  sdk.host.state.focusedUsage = sdk.atom({ context_used: 900, context_max: 1000, total: 150000, compressions: 1 })
  const rail = paneCalls.at(-1).render()
  const card = findElement(rail.type(rail.props), node => typeof node.type === 'function' && node.type.name === 'ContextCard')
  assert.ok(card, 'Context card renders')
  const row = findElement(
    card.type(card.props),
    node => node.props && node.props.style && node.props.style.flexWrap === 'wrap' && treeText(node.props.children).includes('150k')
  )
  assert.ok(row, 'total row carries flexWrap: wrap')
})

test('Context card empty-state row wraps on narrow rails', async () => {
  const { dir, paneCalls } = await loadPlugin({ shell: 'portal' })
  const sdk = await import(pathToFileURL(join(dir, 'sdk-stub.mjs')).href)
  sdk.host.state.focusedUsage = sdk.atom(null)
  const stats = d => ({ available: true, session_id: 'local-abc', turns: 2, steps: 7, compressions: 3, compressions_source: 'log', ...d })
  const card = renderContextCard(paneCalls, { stats: stats({}), usage: null })
  const row = findElement(
    card.tree,
    node => node.props && node.props.style && node.props.style.flexWrap === 'wrap' && treeText(node.props.children).includes('暂无数据')
  )
  assert.ok(row, 'empty-state row carries flexWrap: wrap')
})

test('statsForSession drops a payload for another session', async () => {
  const { mod } = await loadPlugin({ shell: 'portal' })
  const st = { session_id: 'a', compressions: 2 }
  assert.equal(mod.statsForSession(st, 'a'), st)
  assert.equal(mod.statsForSession(st, 'b'), null)
  assert.equal(mod.statsForSession(null, 'a'), null)
  assert.equal(mod.statsForSession(st, ''), null)
})

test('rail order: Context card sits above the Recent actions card, both in card chrome', async () => {
  const { dir, paneCalls, intervals, state } = await loadPlugin({ shell: 'portal' })
  const sdk = await import(pathToFileURL(join(dir, 'sdk-stub.mjs')).href)
  sdk.host.state.focusedUsage = sdk.atom({ context_used: 900, context_max: 1000, total: 150000, compressions: 1 })
  const now = new Date().toISOString()
  state.rest = path =>
    Promise.resolve(
      path === '/state'
        ? {
            updated: now,
            state: 'working',
            history: [{ at: now, t: 'read_file' }],
            ui: { name: '艾玛', language: 'zh' }
          }
        : { available: false }
    )
  intervals[0]()
  await new Promise(resolve => setTimeout(resolve, 20))

  const rail = paneCalls.at(-1).render()
  const root = rail.type(rail.props)
  const children = root.props.children
  const contextIndex = children.findIndex(node => node && typeof node.type === 'function' && node.type.name === 'ContextCard')
  const historyIndex = children.findIndex(node => node && node.props && treeText(node.props.children).includes('最近动作'))
  assert.ok(contextIndex >= 0, 'Context card renders')
  assert.ok(historyIndex >= 0, 'Recent actions card renders')
  assert.ok(contextIndex < historyIndex, 'Context card comes before Recent actions')
  const style = children[historyIndex].props.style
  assert.equal(style.borderRadius, 10)
  assert.match(String(style.border), /^1px solid /)
  assert.equal(style.padding, 10)
})

test('a failed synchronous first register leaves no pane until the startup /state pull retries', async () => {
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'en-US' }, configurable: true })
  let releaseState
  const pendingState = new Promise(resolve => { releaseState = resolve })
  const { paneCalls, paneAttempts, intervals } = await loadPlugin({
    shell: 'portal',
    cachedName: '',
    failPane: 1,
    restImpl: path => {
      if (path === '/state') return pendingState
      if (path === '/config') return Promise.resolve({})
      return Promise.resolve({ available: false })
    }
  })
  // The initial setTitle(fallbackTitle) threw; the startup /state pull is
  // still in flight, so nothing has been registered yet.
  assert.equal(paneAttempts.length, 1)
  assert.equal(paneCalls.length, 0)
  assert.equal(intervals.length, 1)
  releaseState({ available: false })
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(paneCalls.length, 1)
  assert.equal(paneCalls[0].title, 'Assistant')
})

test('MutationObserver re-syncs with the fallback title while paneTitle is still empty', async () => {
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'en-US' }, configurable: true })
  const { paneCalls, observers } = await loadPlugin({
    shell: null,
    cachedName: '',
    failPane: 1,
    restImpl: path => (path === '/state' ? new Promise(() => {}) : Promise.resolve({ available: false }))
  })
  assert.equal(paneCalls.length, 0)
  globalThis.document.documentElement.dataset.shell = 'portal'
  observers[0].cb()
  assert.equal(paneCalls.length, 1)
  assert.equal(paneCalls[0].title, 'Assistant')
  assert.equal(paneData(paneCalls[0]).collapsible, true)
})

test('a shell change after a /state rename keeps the new name (paneTitle wins over fallback)', async () => {
  const { paneCalls, observers, intervals, state } = await loadPlugin({ shell: 'classic', cachedName: '艾玛' })
  assert.equal(paneCalls.at(-1).title, '艾玛')
  state.rest = path => Promise.resolve(path === '/state' ? { ui: { name: 'Emma' } } : { available: false })
  intervals[0]()
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(paneCalls.at(-1).title, 'Emma')
  globalThis.document.documentElement.dataset.shell = 'portal'
  observers[0].cb()
  assert.equal(paneCalls.at(-1).title, 'Emma')
  assert.equal(paneData(paneCalls.at(-1)).collapsible, true)
})

test('a persistent register failure warns once, not on every poll', async () => {
  const originalWarn = console.warn
  let warns = 0
  console.warn = () => { warns += 1 }
  try {
    const { intervals, state } = await loadPlugin({ shell: 'portal', cachedName: '', failPane: 99 })
    state.rest = path => Promise.resolve(path === '/state' ? { ui: { name: '艾玛' } } : { available: false })
    intervals[0]()
    intervals[0]()
    intervals[0]()
    await new Promise(resolve => setTimeout(resolve, 20))
    assert.equal(warns, 1)
  } finally {
    console.warn = originalWarn
  }
})

test('a successful register resets the warn-once streak', async () => {
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'en-US' }, configurable: true })
  const originalWarn = console.warn
  let warns = 0
  console.warn = () => { warns += 1 }
  try {
    const { intervals, state, failNextPane } = await loadPlugin({ shell: 'portal', cachedName: '', failPane: 1 })
    state.rest = path => Promise.resolve(path === '/state' ? { ui: { name: '艾玛' } } : { available: false })
    intervals[0]()
    await new Promise(resolve => setTimeout(resolve, 20))
    assert.equal(warns, 1)
    // A success resets the streak: the next failure warns again.
    globalThis.document.documentElement.dataset.shell = 'classic'
    failNextPane.count = 1
    intervals[0]()
    await new Promise(resolve => setTimeout(resolve, 20))
    assert.equal(warns, 2)
  } finally {
    console.warn = originalWarn
  }
})

test('a disposed instance no longer polls /state', async () => {
  const { disposers, intervals, state, eventHandlers, allCalls } = await loadPlugin({ shell: 'portal' })
  let stateCalls = 0
  state.rest = path => {
    if (path === '/state') stateCalls += 1
    return Promise.resolve(path === '/state' ? { ui: { name: '艾玛' } } : { available: false })
  }
  disposers.forEach(fn => fn())
  intervals[0]()
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(stateCalls, 0)
  // A late broadcast (apply) after dispose must not overwrite the rail state:
  // the chip renders from the module-level $rail and puts name/task in title.
  eventHandlers[0]({ payload: { state: 'working', updated: new Date().toISOString(), task: 'stale-event', ui: { name: '鬼影' } } })
  const chip = allCalls.find(c => c.id === 'chip').render()
  assert.doesNotMatch(chip.type(chip.props).props.title, /鬼影|stale-event/)
})

test('dispose while the /todos probe is in flight leaves no poll behind (even when it rejects)', { timeout: 5000 }, async () => {
  const sink = []
  let rejectTodos
  let todosStarted
  const started = new Promise(resolve => { todosStarted = resolve })
  const todosProbe = new Promise((_, reject) => { rejectTodos = reject })
  const pending = loadPlugin({
    shell: 'portal',
    disposersSink: sink,
    restImpl: path => {
      if (path === '/todos') {
        todosStarted()
        return todosProbe
      }
      return Promise.resolve({ available: false })
    }
  })
  await started
  assert.equal(sink.length >= 1, true)
  sink.forEach(fn => fn())
  rejectTodos(new Error('boom'))
  const { intervals } = await pending
  assert.equal(intervals.length, 0)
})

test('look badge counts only video slots and has no leading space on incomplete sets', async () => {
  const { mod } = await loadPlugin({ shell: 'portal' })
  const posterOnly = {
    complete: false,
    states: { done: { video: null, poster: 'posters/done.jpg' }, error: { video: null, poster: null } }
  }
  assert.equal(mod.extraSlotCount(posterOnly), 0)
  assert.equal(mod.lookSetBadge(posterOnly), '')

  const withVideos = {
    complete: false,
    states: { done: { video: 'done.mp4', poster: null }, error: { video: 'error.mp4', poster: 'posters/error.jpg' } }
  }
  assert.equal(mod.extraSlotCount(withVideos), 2)
  assert.equal(mod.lookSetBadge(withVideos), '+2')

  const complete = { complete: true, states: { done: { video: 'done.mp4', poster: null } } }
  assert.equal(mod.lookSetBadge(complete), '5/5 +1')

  // Wiring: the Sets panel actually renders the badge from lookSetBadge —
  // a poster-only optional slot must not add "+N", and an incomplete set with
  // an optional video must not get a leading space.
  const renderBadges = sets => {
    globalThis.__railTestState = [{ active: 'not-a-set', sets, rotate: { mode: 'manual', every_min: 360 } }]
    try {
      const tree = mod.SetsPanel({ open: true, onClose: () => {}, lang: 'zh', onChanged: () => {} })
      return findAll(tree, node => node.props && node.props.style && node.props.style.fontSize === 10).map(node =>
        treeText(node.props.children)
      )
    } finally {
      delete globalThis.__railTestState
    }
  }
  assert.ok(renderBadges([posterOnly]).every(text => text.trim() !== '+1' && text.trim() !== '+2'))
  assert.ok(renderBadges([withVideos]).includes('+2'))
})

test('lookMediaFor serves done/error own clips and falls back per kind to idle', async () => {
  const { mod } = await loadPlugin({ shell: 'portal' })
  const base = '/api/plugins/hermes-status-rail/media/night'
  const looks = {
    active: 'night',
    sets: [{
      id: 'night',
      states: {
        idle: { video: 'idle.mp4', poster: 'posters/idle.jpg' },
        working: { video: 'working.mp4', poster: 'posters/working.jpg' },
        done: { video: 'done.mp4', poster: 'posters/done.jpg' },
        // error has only a poster: its video must borrow idle, poster stays own
        error: { video: null, poster: 'posters/error.jpg' }
      }
    }]
  }
  assert.deepEqual(mod.lookMediaFor(looks, 'done'), {
    video: `${base}/done?kind=video`,
    poster: `${base}/done?kind=poster`
  })
  assert.deepEqual(mod.lookMediaFor(looks, 'error'), {
    video: `${base}/idle?kind=video`,
    poster: `${base}/error?kind=poster`
  })

  // done with only a video: poster borrows idle
  const videoOnly = {
    active: 'night',
    sets: [{ id: 'night', states: {
      idle: { video: 'idle.mp4', poster: 'posters/idle.jpg' },
      done: { video: 'done.mp4', poster: null }
    } }]
  }
  assert.deepEqual(mod.lookMediaFor(videoOnly, 'done'), {
    video: `${base}/done?kind=video`,
    poster: `${base}/idle?kind=poster`
  })

  // Required states never borrow idle: a missing working clip stays null.
  const bare = {
    active: 'night',
    sets: [{ id: 'night', states: {
      idle: { video: 'idle.mp4', poster: 'posters/idle.jpg' },
      working: { video: null, poster: null }
    } }]
  }
  assert.deepEqual(mod.lookMediaFor(bare, 'working'), { video: null, poster: null })
  // An optional slot with nothing of its own borrows idle for both kinds.
  assert.deepEqual(mod.lookMediaFor(bare, 'done'), {
    video: `${base}/idle?kind=video`,
    poster: `${base}/idle?kind=poster`
  })

  // No active look → null so Avatar falls back to ui.media (legacy path).
  assert.equal(mod.lookMediaFor({ active: null, sets: [] }, 'done'), null)
  assert.equal(mod.lookMediaFor(null, 'error'), null)

  // An unknown state (a newer host state) keeps the active look by playing
  // its idle clip instead of dropping to the code-drawn avatar.
  assert.deepEqual(mod.lookMediaFor(looks, 'compacting'), {
    video: `${base}/idle?kind=video`,
    poster: `${base}/idle?kind=poster`
  })
})

test('builtin avatar animates per state with inline SVG and honours reduced motion', async () => {
  const { paneCalls } = await loadPlugin({ shell: 'portal' })
  const rail = paneCalls.at(-1).render()
  const tree = rail.type(rail.props)
  const avatarEl = findElement(tree, node => typeof node.type === 'function' && node.type.name === 'Avatar')
  assert.ok(avatarEl, 'rail renders an Avatar')
  const builtinEl = findElement(
    avatarEl.type(avatarEl.props),
    node => typeof node.type === 'function' && node.type.name === 'BuiltinAvatar'
  )
  assert.ok(builtinEl, 'builtin avatar is the default')
  const render = state => builtinEl.type({ ...builtinEl.props, state, color: '#4a9eff', name: '艾玛' })

  const seen = new Set()
  for (const st of ['idle', 'thinking', 'working', 'creating', 'milestone', 'done', 'error']) {
    const node = render(st)
    assert.equal(node.props.className, 'rail-avatar', st)
    assert.equal(node.props.style.pointerEvents, 'none', st)
    assert.equal(node.props.style.aspectRatio, '1 / 1', st)
    assert.equal(node.props.style.maxWidth, 260, st)
    const svg = findElement(node, n => n.type === 'svg')
    assert.ok(svg && Array.isArray(svg.props.children) && svg.props.children.length >= 1, `${st} draws inline svg`)
    const animations = findAll(
      node,
      n => n.props && n.props.style && typeof n.props.style.animation === 'string' && n.props.style.animation !== 'none'
    ).map(n => n.props.style.animation)
    assert.ok(animations.length >= 1, `${st} has motion`)
    const key = animations.join('|')
    assert.ok(!seen.has(key), `${st} must have its own motion`)
    seen.add(key)
  }

  const styleText = findAll(tree, n => n.type === 'style').map(n => n.props.children).join('')
  for (const name of ['railBreathe', 'railDots', 'railFlow', 'railTwinkle', 'railSettle', 'railShake']) {
    assert.ok(styleText.includes(`@keyframes ${name}`), `keyframes ${name} missing`)
  }
  assert.ok(styleText.includes('@media (prefers-reduced-motion: reduce)'))
  assert.ok(styleText.includes('.rail-avatar *{animation:none !important}'))
  // railFlow must travel exactly one dasharray period (34 + 255) so the loop seam is invisible.
  assert.ok(styleText.includes('@keyframes railFlow{0%{stroke-dashoffset:0}50%{stroke-dashoffset:-144.5}100%{stroke-dashoffset:-289}}'))
})

test('returning to the committed shell chrome ends the warn-once streak', async () => {
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'en-US' }, configurable: true })
  const originalWarn = console.warn
  let warns = 0
  console.warn = () => { warns += 1 }
  try {
    const { intervals, state, failNextPane } = await loadPlugin({ shell: 'portal' })
    state.rest = path => Promise.resolve(path === '/state' ? { ui: { name: '艾玛' } } : { available: false })
    intervals[0]()
    await new Promise(resolve => setTimeout(resolve, 20))
    assert.equal(warns, 0)
    // Switching to classic fails and commits nothing: the pane is still on the
    // portal chrome that registered cleanly.
    globalThis.document.documentElement.dataset.shell = 'classic'
    failNextPane.count = 1
    intervals[0]()
    await new Promise(resolve => setTimeout(resolve, 20))
    assert.equal(warns, 1)
    // Switching back hits the unchanged-chrome early return — the streak ends.
    globalThis.document.documentElement.dataset.shell = 'portal'
    intervals[0]()
    await new Promise(resolve => setTimeout(resolve, 20))
    // A later rename that fails must warn again.
    state.rest = path => Promise.resolve(path === '/state' ? { ui: { name: '新名' } } : { available: false })
    failNextPane.count = 1
    intervals[0]()
    await new Promise(resolve => setTimeout(resolve, 20))
    assert.equal(warns, 2)
  } finally {
    console.warn = originalWarn
  }
})

test('looks drawer links to the sample look pack', async () => {
  const { mod } = await loadPlugin({ shell: 'portal' })
  globalThis.__railTestState = [{ active: null, sets: [], rotate: { mode: 'manual', every_min: 360 } }]
  let tree
  try {
    tree = mod.SetsPanel({ open: true, onClose: () => {}, lang: 'zh', onChanged: () => {} })
  } finally {
    delete globalThis.__railTestState
  }
  const link = findElement(
    tree,
    n => n.type === 'a' && n.props && typeof n.props.href === 'string' && n.props.href.includes('/hermes-status-rail-sample-look.zip')
  )
  assert.ok(link, 'drawer offers the sample pack download')
  assert.ok(link.props.href.endsWith('/hermes-status-rail-sample-look.zip'))
  assert.equal(link.props.target, '_blank')
  assert.ok(String(link.props.rel).includes('noopener'))
  assert.equal(link.props.children, '下载示例形象包（zip）')
})

// Render the Looks drawer with an injected /sets payload. useState order in
// SetsPanel: info, err, busy, renaming, draft, sampleBusy.
function renderSetsPanel(mod, info, opts = {}) {
  const { busy = '', sampleBusy = false, onChanged = () => {} } = opts
  globalThis.__railTestState = [info, '', busy, '', '', sampleBusy]
  try {
    return mod.SetsPanel({ open: true, onClose: () => {}, lang: 'zh', onChanged })
  } finally {
    delete globalThis.__railTestState
  }
}

const SAMPLE_INFO = {
  active: null,
  sets: [],
  rotate: { mode: 'manual', every_min: 360 },
  sample: {
    set_id: 'sample-look',
    installed: false,
    url: 'https://example.test/sample-look/hermes-status-rail-sample-look.zip'
  }
}

test('looks drawer one-click sample pack: label follows install state and posts once', async () => {
  const calls = []
  const { mod } = await loadPlugin({
    shell: 'portal',
    restImpl: (path, opts) => {
      calls.push([path, opts])
      if (path === '/sets') return Promise.resolve(SAMPLE_INFO)
      if (path === '/sample-pack') return Promise.resolve({ ok: true })
      return Promise.resolve({ available: false })
    }
  })

  let tree = renderSetsPanel(mod, SAMPLE_INFO)
  let text = treeText(tree)
  assert.ok(text.includes('一键拉取示例形象包'), 'not installed → install label')
  assert.ok(!text.includes('已安装示例形象套'), 'no installed hint before installing')
  // The plain zip link follows the URL the backend hands out.
  const link = findElement(
    tree,
    n => n.type === 'a' && n.props && typeof n.props.href === 'string' && n.props.href.includes('/hermes-status-rail-sample-look.zip')
  )
  assert.equal(link.props.href, SAMPLE_INFO.sample.url)

  let changed = 0
  tree = renderSetsPanel(mod, SAMPLE_INFO, { onChanged: () => { changed += 1 } })
  const button = findElement(
    tree,
    n => n.type === 'button' && n.props && n.props.children === '一键拉取示例形象包'
  )
  assert.ok(button, 'drawer offers the one-click install')
  const setsBefore = calls.filter(([path]) => path === '/sets').length
  button.props.onClick()
  await new Promise(resolve => setTimeout(resolve, 0))
  const post = calls.find(([path]) => path === '/sample-pack')
  assert.ok(post, 'clicking the button posts to /sample-pack')
  assert.equal(post[1] && post[1].method, 'POST')
  assert.equal(post[1].timeoutMs, 120000, 'the download gets the long timeout')
  assert.ok(
    calls.filter(([path]) => path === '/sets').length > setsBefore,
    'the drawer reloads /sets after installing'
  )
  assert.equal(changed, 1, 'onChanged fires so the rail picks up the new look')

  const installed = { ...SAMPLE_INFO, sample: { ...SAMPLE_INFO.sample, installed: true } }
  tree = renderSetsPanel(mod, installed)
  text = treeText(tree)
  assert.ok(text.includes('重新拉取示例形象包'), 'installed → reinstall label')
  assert.ok(text.includes('已安装示例形象套'), 'installed hint')
})

test('looks drawer sample pack shows the busy state and disables the button while downloading', async () => {
  const { mod } = await loadPlugin({ shell: 'portal', restImpl: () => Promise.resolve(SAMPLE_INFO) })
  const tree = renderSetsPanel(mod, SAMPLE_INFO, { sampleBusy: true })
  assert.ok(treeText(tree).includes('下载中…'))
  const button = findElement(
    tree,
    n => n.type === 'button' && n.props && n.props.children === '下载中…'
  )
  assert.ok(button)
  assert.equal(button.props.disabled, true)
})

test('clicking while a download is in flight does not post the install twice', async () => {
  const calls = []
  const { mod } = await loadPlugin({
    shell: 'portal',
    restImpl: path => {
      calls.push(path)
      return Promise.resolve(SAMPLE_INFO)
    }
  })
  const seen = []
  globalThis.__railTestCalls = seen
  try {
    const tree = renderSetsPanel(mod, SAMPLE_INFO, { sampleBusy: true })
    const button = findElement(
      tree,
      n => n.type === 'button' && n.props && n.props.children === '下载中…'
    )
    assert.ok(button)
    button.props.onClick()
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.ok(!calls.includes('/sample-pack'), 'no second install request while one is running')
    assert.deepEqual(seen.filter(c => c.initial === false).map(c => c.next), [], 'the busy flag stays as it is')
  } finally {
    delete globalThis.__railTestCalls
  }
})

test('looks drawer sample pack busy flag is independent of the shared busy key', async () => {
  const { mod } = await loadPlugin({ shell: 'portal', restImpl: () => Promise.resolve(SAMPLE_INFO) })
  // Another drawer action in flight (busy='set-1-idle-video') must not hide the
  // install label, and the sample flag must not hide the other actions either.
  const tree = renderSetsPanel(mod, SAMPLE_INFO, { busy: 'set-1-idle-video' })
  const text = treeText(tree)
  assert.ok(text.includes('一键拉取示例形象包'), 'shared busy key does not switch the sample label')
  assert.ok(!text.includes('下载中…'))
})

test('looks drawer hides the one-click button when an older backend sends no sample block', async () => {
  const { mod } = await loadPlugin({ shell: 'portal' })
  const legacy = { active: null, sets: [], rotate: { mode: 'manual', every_min: 360 } }
  const tree = renderSetsPanel(mod, legacy)
  assert.ok(!treeText(tree).includes('拉取示例形象包'), 'no one-click button without a sample block')
  const link = findElement(
    tree,
    n => n.type === 'a' && n.props && typeof n.props.href === 'string' && n.props.href.includes('/hermes-status-rail-sample-look.zip')
  )
  assert.ok(link, 'plain zip link stays as the fallback')
  assert.ok(link.props.href.endsWith('/hermes-status-rail-sample-look.zip'))
})

test('clicking the install button enters and leaves the downloading state', async () => {
  let release
  const { mod } = await loadPlugin({
    shell: 'portal',
    restImpl: path => {
      if (path === '/sets') return Promise.resolve(SAMPLE_INFO)
      if (path === '/sample-pack') return new Promise(resolve => { release = resolve })
      return Promise.resolve({ available: false })
    }
  })
  const seen = []
  globalThis.__railTestCalls = seen
  try {
    const tree = renderSetsPanel(mod, SAMPLE_INFO)
    const button = findElement(
      tree,
      n => n.type === 'button' && n.props && n.props.children === '一键拉取示例形象包'
    )
    assert.ok(button)
    button.props.onClick()
    const sampleFlags = () => seen.filter(c => c.initial === false).map(c => c.next)
    assert.deepEqual(sampleFlags(), [true], 'the busy flag flips before the download answers')
    release({ ok: true })
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.deepEqual(sampleFlags(), [true, false], 'the busy flag clears once the download finished')
  } finally {
    delete globalThis.__railTestCalls
  }
})

test('a failed install clears the busy flag and shows the error', async () => {
  const { mod } = await loadPlugin({
    shell: 'portal',
    restImpl: path => {
      if (path === '/sets') return Promise.resolve(SAMPLE_INFO)
      if (path === '/sample-pack') return Promise.reject(new Error('sample pack download failed'))
      return Promise.resolve({ available: false })
    }
  })
  const seen = []
  globalThis.__railTestCalls = seen
  try {
    const tree = renderSetsPanel(mod, SAMPLE_INFO)
    const button = findElement(
      tree,
      n => n.type === 'button' && n.props && n.props.children === '一键拉取示例形象包'
    )
    button.props.onClick()
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.deepEqual(
      seen.filter(c => c.initial === false).map(c => c.next),
      [true, false],
      'the busy flag is cleared on failure too'
    )
    const messages = seen.filter(c => c.initial === '' && typeof c.next === 'string' && c.next)
    assert.ok(
      messages.some(c => c.next === 'sample pack download failed'),
      'the failure message reaches the drawer'
    )
  } finally {
    delete globalThis.__railTestCalls
  }
})

test('a finished drawer action clears only its own busy key', async () => {
  const { mod } = await loadPlugin({
    shell: 'portal',
    restImpl: () => Promise.resolve(SAMPLE_INFO)
  })
  const seen = []
  globalThis.__railTestCalls = seen
  try {
    const tree = renderSetsPanel(mod, SAMPLE_INFO)
    const button = findElement(
      tree,
      n => n.type === 'button' && n.props && n.props.children === '+ 新建一套'
    )
    assert.ok(button, 'new-look button present')
    button.props.onClick()
    await new Promise(resolve => setTimeout(resolve, 0))
    const cleanups = seen.filter(c => typeof c.next === 'function').map(c => c.next)
    assert.equal(cleanups.length, 1, 'run() clears the busy key with an updater')
    assert.equal(cleanups[0]('new'), '', 'the finished action clears its own key')
    assert.equal(cleanups[0]('other-action'), 'other-action', 'another action keeps its key')
  } finally {
    delete globalThis.__railTestCalls
  }
})

test('preview row includes done and error so optional clips are easy to check', async () => {
  const { mod, paneCalls } = await loadPlugin({ shell: 'portal' })
  assert.deepEqual(mod.PREVIEW_STATES, [
    'idle', 'thinking', 'working', 'creating', 'milestone', 'done', 'error'
  ])
  const rail = paneCalls.at(-1).render()
  const tree = rail.type(rail.props)
  const previewTexts = findAll(tree, node =>
    node && node.type === 'button' && typeof node.props.children === 'string'
  ).map(node => node.props.children)
  assert.ok(previewTexts.includes('Done'), 'preview row should offer done')
  assert.ok(previewTexts.includes('Error'), 'preview row should offer error')
})
