// Hermes status rail — desktop half (disk plugin: no build step, jsx()/jsxs() only).
//
// Data: ctx.rest('/state') every 2 s as a fallback, plus
// host.onEvent('plugin.hermes-status-rail.state') for instant pushes.
// Task card: prefers tasks_by_session[focused session], else the global plan —
// never reads the URL hash.
//
// Generic by design: name, language, avatar and media come from the agent half's
// `ui` block (plugin settings). With avatar = "builtin" the avatar is drawn in
// code, so the plugin ships no personal media at all.
import * as sdk from '@hermes/plugin-sdk'
import { useEffect, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

// Namespace import + runtime lookup: an older Hermes shell without
// ctx.storage still loads the rail (generic tab title until /config answers).
const { host, useValue, haptic, atom } = sdk

const PLUGIN_ID = 'hermes-status-rail'

// Sample look pack (five 512×512 clips + covers, CC0) shipped as a GitHub
// Release asset. Two ways in: the Looks drawer's one-click install asks the
// backend to download + verify the pinned zip (POST /sample-pack; the backend
// owns the pinned URL/sha256 and also returns it in GET /sets), and this
// constant is the plain-link fallback for an older backend that sends no
// `sample` block.
const SAMPLE_PACK_URL =
  'https://github.com/lee1985-cn/hermes-status-rail/releases/download/v0.9.4/hermes-status-rail-sample-look.zip'

// One snapshot shared by the rail and the status-bar chip: polled once.
const $rail = atom(null)

// The pane's chrome follows the shell; one observer per module instance, torn
// down on dispose so a reloaded plugin never leaves a second watcher behind.
let shellObserver = null
let activeDispose = null

const COLORS = {
  idle: '#4a9eff',
  thinking: '#a06bff',
  working: '#ffa33d',
  creating: '#35d0c0',
  milestone: '#ffd24a',
  done: '#3ddc84',
  error: '#ff5d5d'
}

// Preview row states. done / error are included so their optional clips can
// be checked without waiting for a real turn to finish.
const PREVIEW_STATES = ['idle', 'thinking', 'working', 'creating', 'milestone', 'done', 'error']

const DEFAULT_UI = { name: 'Hermes', tagline: 'Hermes', avatar: 'builtin', media: {} }

// Locale bundles. Resolution: active app locale → English → the key itself.
const MESSAGES = {
  en: {
    'pane.title': 'Assistant',
    'state.idle': 'Idle',
    'state.thinking': 'Thinking',
    'state.working': 'Working',
    'state.creating': 'Creating',
    'state.milestone': 'Milestone',
    'state.done': 'Done',
    'state.error': 'Error',
    'plan.title': 'Current plan',
    'plan.empty': 'No plan yet',
    'plan.allDone': 'all done',
    'history.title': 'Recent actions',
    'history.empty': 'Nothing yet',
    'ctx.title': 'Context',
    'ctx.empty': 'No data yet',
    'ctx.total': n => `Total ${n} tokens`,
    'ctx.compressions': n => `${n} compaction${n === 1 ? '' : 's'} in this chat`,
    'ctx.compressionsApprox': n => `~${n} compaction${n === 1 ? '' : 's'} (may undercount)`,
    'ctx.compressionsTip': 'Context compactions across this conversation',
    'ctx.compressionsApproxTip':
      'Counted from stored summaries, or the logs may have rotated older compactions out — can undercount',
    'ctx.tipIn': 'in',
    'ctx.tipOut': 'out',
    'ctx.tipCache': 'cache hit',
    'ctx.tipCalls': 'calls',
    'stats.title': 'Session',
    'stats.turns': n => `${n} turn${n === 1 ? '' : 's'}`,
    'stats.steps': n => `${n} step${n === 1 ? '' : 's'}`,
    'updated': when => `Updated ${when}`,
    'preview.title': 'Preview state (this card only)',
    'preview.on': 'preview',
    'sets.manage': 'Looks',
    'sets.title': 'Looks',
    'sets.new': 'New look',
    'sets.empty': 'No looks yet',
    'sets.use': 'Use',
    'sets.active': 'active',
    'sets.rename': 'Rename',
    'sets.delete': 'Delete',
    'sets.video': 'Video',
    'sets.poster': 'Change cover',
    'sets.remove': 'Remove',
    'sets.rotate': 'Auto rotate',
    'sets.manual': 'Manual',
    'sets.inRotation': 'In rotation',
    'sets.excluded': 'Skipped',
    'sets.pool': 'pool',
    'sets.allExcluded': 'Every look is skipped — auto rotate has nothing to show.',
    'sets.every': 'Every',
    'sets.minutes': 'min',
    'sets.close': 'Close',
    'sets.confirm': 'Delete this look and all its files?',
    'sets.uploading': 'Uploading…',
    'sets.files': 'States',
    'sets.optional': 'Optional states (empty = reuse idle)',
    'sets.hint': 'One look = five clips (idle / thinking / working / creating / milestone). The cover is the clip’s first frame — tap a thumbnail to change one. Done / error are optional and fall back to idle when left empty.',
    'sets.sample': 'Sample look pack (zip)',
    'sets.sampleGet': 'Install sample pack',
    'sets.sampleAgain': 'Reinstall sample pack',
    'sets.sampleBusy': 'Downloading…',
    'sets.sampleReady': 'Sample look pack installed',
    'sets.needBackend': 'Backend unavailable — update the plugin.',
    'todo.title': 'Pending tasks',
    'todo.pageTitle': 'Pending tasks',
    'todo.waiting': 'yours',
    'todo.mine': 'mine',
    'todo.external': 'upstream',
    'todo.oldest': 'oldest',
    'todo.days': days => `${days}d`,
    'todo.none': 'No ledger yet',
    'todo.updated': when => `updated ${when}`,
    'todo.new': 'New task',
    'todo.addTitle': 'What needs doing?',
    'todo.who': 'Blocked on',
    'todo.next': 'Next step',
    'todo.save': 'Add',
    'todo.cancel': 'Cancel',
    'todo.done': 'Done',
    'todo.archive': 'Close out',
    'todo.postpone': 'Postpone',
    'todo.detail': 'Detail',
    'todo.undo': 'Undo',
    'todo.closed': 'Closed',
    'todo.blocked': 'Blocked on',
    'todo.raised': 'Raised',
    'todo.checked': 'Checked',
    'todo.warn': 'over 7 days',
    'todo.refresh': 'Refresh',
    'todo.failed': 'Action failed',
    'todo.allDone': 'Nothing open — the ledger is clear',
    'todo.openPage': 'Open the list',
    'todo.bucket.you': 'Owner',
    'todo.bucket.mine': name => name || 'Assistant',
    'todo.bucket.external': 'Upstream',
    'todo.bucket.auto': 'Automatic',
    'todo.bucket.cond': 'Conditional',
    'todo.bucket.other': 'Other',
    'todo.bucket.decided': 'Decided',
    'todo.readOnly': 'Read-only: this profile has no scripts/todo_ledger.py, so the ledger can be read but not changed here.'
  },
  zh: {
    'pane.title': '助手',
    'state.idle': '待机',
    'state.thinking': '思考中',
    'state.working': '干活中',
    'state.creating': '创作中',
    'state.milestone': '达成里程碑',
    'state.done': '完成',
    'state.error': '出错了',
    'plan.title': '本轮任务',
    'plan.empty': '还没有任务计划',
    'plan.allDone': '已完成',
    'history.title': '最近动作',
    'history.empty': '还没动手',
    'ctx.title': '上下文',
    'ctx.empty': '暂无数据',
    'ctx.total': n => `累计 ${n} tokens`,
    'ctx.compressions': n => `本对话压缩 ${n} 次`,
    'ctx.compressionsApprox': n => `约 ${n} 次压缩（可能少算）`,
    'ctx.compressionsTip': '这段对话累计被压缩的次数',
    'ctx.compressionsApproxTip':
      '日志保留期有限，或只能按会话库里的摘要行估算；原地压缩会覆盖旧摘要，可能少算',
    'ctx.tipIn': '输入',
    'ctx.tipOut': '输出',
    'ctx.tipCache': '缓存命中',
    'ctx.tipCalls': '调用',
    'stats.title': '会话',
    'stats.turns': n => `${n} 轮`,
    'stats.steps': n => `${n} 步`,
    'updated': when => `更新于 ${when}`,
    'preview.title': '预览状态（只影响这块卡片）',
    'preview.on': '预览中',
    'sets.manage': '形象',
    'sets.title': '形象套',
    'sets.new': '新建一套',
    'sets.empty': '还没有形象套',
    'sets.use': '使用',
    'sets.active': '当前',
    'sets.rename': '改名',
    'sets.delete': '删除',
    'sets.video': '视频',
    'sets.poster': '换封面',
    'sets.remove': '删',
    'sets.rotate': '自动轮换',
    'sets.manual': '手动',
    'sets.inRotation': '参与轮换',
    'sets.excluded': '不轮换',
    'sets.pool': '轮换池',
    'sets.allExcluded': '全部不轮换，轮换没有可用形象。',
    'sets.every': '每',
    'sets.minutes': '分钟',
    'sets.close': '关闭',
    'sets.confirm': '删除这套和它的全部素材？',
    'sets.uploading': '上传中…',
    'sets.files': '五个状态',
    'sets.optional': '可选状态（留空就沿用空闲的画面）',
    'sets.hint': '一套 = 五个状态视频。封面自动取视频首帧，点缩略图可以手动换。完成/出错两条可选，不传就沿用空闲。',
    'sets.sample': '下载示例形象包（zip）',
    'sets.sampleGet': '一键拉取示例形象包',
    'sets.sampleAgain': '重新拉取示例形象包',
    'sets.sampleBusy': '下载中…',
    'sets.sampleReady': '已安装示例形象套',
    'sets.needBackend': '后端没就绪，先更新插件。',
    'todo.title': '待办台账',
    'todo.pageTitle': '待办台账',
    'todo.waiting': '等你拍板',
    'todo.mine': '我',
    'todo.external': '上游',
    'todo.oldest': '最老',
    'todo.days': days => `${days} 天`,
    'todo.none': '还没有台账',
    'todo.updated': when => `台账更新于 ${when}`,
    'todo.new': '新建待办',
    'todo.addTitle': '要做什么？',
    'todo.who': '卡在谁',
    'todo.next': '下一步',
    'todo.save': '加进台账',
    'todo.cancel': '取消',
    'todo.done': '完成',
    'todo.archive': '结案归档',
    'todo.postpone': '推迟',
    'todo.detail': '详情',
    'todo.undo': '撤销',
    'todo.closed': '已结案',
    'todo.blocked': '卡在',
    'todo.raised': '提出',
    'todo.checked': '最后核对',
    'todo.warn': '超 7 天',
    'todo.refresh': '刷新',
    'todo.failed': '操作失败',
    'todo.allDone': '没有未结项',
    'todo.openPage': '打开清单',
    'todo.bucket.you': '主人',
    'todo.bucket.mine': name => name || '艾玛',
    'todo.bucket.external': '上游',
    'todo.bucket.auto': '自动',
    'todo.bucket.cond': '条件',
    'todo.bucket.other': '其他',
    'todo.bucket.decided': '已拍板',
    'todo.readOnly': '只读：这个 profile 没有 scripts/todo_ledger.py，台账能看但在这儿改不了。'
  }
}

// Language: the agent half resolves the setting (auto → app/OS language) and
// puts it in state.ui.language. Never depends on ctx.i18n, which older shells
// do not expose to disk plugins.
const detectLang = () => {
  const nav = typeof navigator !== 'undefined' ? String(navigator.language || '') : ''
  return nav.toLowerCase().startsWith('zh') ? 'zh' : 'en'
}
const tr = (lang, key, ...args) => {
  const bundle = MESSAGES[lang] || MESSAGES.en
  const value = bundle[key] !== undefined ? bundle[key] : MESSAGES.en[key]
  return typeof value === 'function' ? value(...args) : typeof value === 'string' ? value : key
}

const STALE_MS = 15 * 60 * 1000
const WORK_STALE_MS = 5 * 60 * 1000 // working/thinking older than this reads as idle
const BG_TTL_MS = 90 * 1000 // state written by a background turn: flash, then back
const DONE_TTL_MS = 25 * 1000
const MILESTONE_TTL_MS = 30 * 1000
const PLAN_TTL_MS = 10 * 60 * 1000
const PLAN_DONE_TTL_MS = 60 * 1000
// This session's own plan is the session's record: it stays on the card after the
// last item is ticked, so a finished round still reads "6/6 已完成" instead of
// "还没有任务计划". Only a day-old plan is dropped.
const OWN_PLAN_TTL_MS = 24 * 60 * 60 * 1000

const BASE = '/api/plugins/hermes-status-rail/assets/'
// Absolute paths (the per-set media routes) pass through untouched; legacy
// relative paths still resolve under the assets dir.
const asset = p => (!p ? '' : String(p).startsWith('/') ? String(p) : BASE + p)

// ctx.rest captured in register(): the sanctioned door to our own backend
// namespace. The component tree lives at module level, so it needs this handle.
// Supports { method, body, upload } — upload is a single-file multipart post.
let REST = null
// pull() from register(): the rail's own refresh, reused after a look switch.
let PULL = null
const rest = (path, opts) => {
  if (!REST) return Promise.reject(new Error('plugin backend not ready'))
  return Promise.resolve(REST(path, opts))
}

// Capability report to our own backend (deduped + logged there): one line per
// (plugin version, shell atoms, stored id, switches) so a hidden optional block
// can be told apart from a stale loaded plugin copy from the log alone.
let DIAG_KEY = ''
function maybeDiag(ctx, data) {
  try {
    const storedAtomNow = host && host.state && host.state.focusedStoredSessionId
    const stored =
      storedAtomNow && typeof storedAtomNow.get === 'function' ? storedAtomNow.get() : null
    const show = (data && data.ui && data.ui.show) || {}
    const info = {
      version: (data && data.version) || '',
      has_stored: Boolean(storedAtomNow),
      has_usage: Boolean(host && host.state && host.state.focusedUsage),
      stored_prefix: stored ? String(stored).slice(0, 12) : '',
      show: {
        context: show.context !== false,
        stats: show.stats !== false,
        todos: show.todos !== false,
        preview: show.preview !== false,
        plan: show.plan !== false,
        history: show.history !== false
      }
    }
    const key = JSON.stringify(info)
    if (key === DIAG_KEY) return
    DIAG_KEY = key
    Promise.resolve(ctx.rest('/diag', { method: 'POST', body: info })).catch(() => {})
  } catch (e) {}
}

const ts = v => {
  const t = Date.parse(v || '')
  return Number.isFinite(t) ? t : 0
}

const hhmmss = v => {
  const t = ts(v)
  if (!t) return '—'
  const d = new Date(t)
  const p = n => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

/** Frontend clock correction: each kind of timestamp has its own TTL. */
function effectiveState(data, now) {
  const raw = String(data.state || 'idle')
  const age = now - ts(data.updated)
  if (raw === 'done' && age > DONE_TTL_MS) return 'idle'
  if (raw === 'milestone' && age > MILESTONE_TTL_MS) return 'idle'
  if (data.bg && (raw === 'working' || raw === 'creating' || raw === 'thinking') && age > BG_TTL_MS) return 'idle'
  if ((raw === 'working' || raw === 'thinking') && age > WORK_STALE_MS) return 'idle'
  if (raw === 'creating' && age > STALE_MS) return 'idle'
  return raw
}

/** Which task card this session should show. */
function planFor(data, sid) {
  const bySess = data.tasks_by_session && typeof data.tasks_by_session === 'object' ? data.tasks_by_session : {}
  if (sid && bySess[sid] && Array.isArray(bySess[sid].tasks)) {
    return { tasks: bySess[sid].tasks, at: bySess[sid].ts || data.tasks_ts, own: true }
  }
  return {
    tasks: Array.isArray(data.tasks) ? data.tasks : [],
    at: data.tasks_ts,
    own: !data.tasks_owner || !sid || data.tasks_owner === sid
  }
}

function planVisible(plan, state, now, stateAge) {
  const tasks = plan.tasks || []
  if (!tasks.length) return []
  const age = now - ts(plan.at)
  const allDone = tasks.every(t => t.done || t.s === 'cancelled')
  // A plan borrowed from another session (global fallback) is the only one that
  // ages out quickly: the user is looking at a session that never had a plan.
  if (!plan.own) {
    if (allDone && age > PLAN_DONE_TTL_MS) return []
    if (stateAge > PLAN_TTL_MS) return []
    return tasks
  }
  // This session's own plan: keep it after completion (the header then shows the
  // "all done" chip) — "no plan yet" is reserved for a session that has none.
  if (age > OWN_PLAN_TTL_MS) return []
  return tasks
}

const mark = t => (t.done ? '✓' : t.s === 'cancelled' ? '✕' : t.s === 'in_progress' ? '●' : '○')

// ------------------------------------------------------------ context meter
//
// The focused session's live usage comes straight from the desktop host
// (`host.state.focusedUsage`), the same payload the built-in status-bar
// context gauge reads — streamed by the backend, no RPC and no polling.
//   context_used / context_max → current prompt pressure vs the model window
//   context_percent             → the backend's rounded share (0-100)
//   total                       → the session's cumulative tokens
//                                 (input + cache read/write + output)
//   compressions                → compactions of this conversation so far;
//                                 the plugin counts them itself in
//                                 /session-stats (agent.log across the
//                                 compression lineage), the host's
//                                 usage.compressions is only a fallback and
//                                 the larger of the two wins
// A fresh draft or a resumed session with no turn in this gateway process
// carries no numbers; the card then shows a dash rather than a fake 0.

const NO_USAGE = atom(null)

/** 375000 → "375k", 33700000 → "33.7M" — same rules as the built-in gauge. */
const compactNumber = value => {
  const num = Number(value ?? 0)
  if (!Number.isFinite(num) || num <= 0) return '0'
  const scaled = (v, suffix) => `${v.toFixed(1).replace(/\.0$/, '')}${suffix}`
  if (num >= 999950) return scaled(num / 1000000, 'M')
  if (num >= 999.5) return scaled(num / 1000, 'k')
  return `${Math.round(num)}`
}

function contextStats(usage) {
  if (!usage || typeof usage !== 'object') return null
  const used = Number(usage.context_used)
  const max = Number(usage.context_max)
  const hasCtx = Number.isFinite(max) && max > 0 && Number.isFinite(used) && used >= 0
  const rawPct =
    typeof usage.context_percent === 'number' && Number.isFinite(usage.context_percent)
      ? usage.context_percent
      : hasCtx
        ? (used / max) * 100
        : 0
  const total = Number(usage.total)
  // Compactions of this conversation. Whitelist: only a finite number or a
  // non-blank numeric string counts, so null / '' / ' ' / booleans / [] never
  // coerce to 0 or 1. The host's usage.compressions is only a fallback now —
  // the Context card prefers the plugin's own /session-stats count (max of
  // the two).
  const compressions = parseCompressionCount(usage.compressions)
  return {
    hasCtx,
    used: hasCtx ? used : 0,
    max: hasCtx ? max : 0,
    pct: Math.max(0, Math.min(100, Math.round(rawPct))),
    estimated: Boolean(usage.context_estimated),
    total: Number.isFinite(total) && total > 0 ? total : 0,
    compressions
  }
}

// The /session-stats payload is only for the session it was fetched for; a
// response for a previous session must not paint this one's card.
function statsForSession(stats, storedSid) {
  return stats && storedSid && stats.session_id === storedSid ? stats : null
}

/** Non-negative integer compaction count, or null when the payload has none. */
function parseCompressionCount(raw) {
  const num =
    typeof raw === 'number'
      ? raw
      : typeof raw === 'string' && raw.trim() !== ''
        ? Number(raw)
        : NaN
  return Number.isFinite(num) && num >= 0 ? Math.round(num) : null
}

/** 45s / 4m / 1h 5m — compact elapsed time for the session row. */
const compactDuration = ms => {
  const s = Math.max(0, Math.floor(ms / 1000))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  const rem = m % 60
  return rem ? `${h}h ${rem}m` : `${h}h`
}

/** Elapsed time of the session: ended_at when closed, else the clock. */
function sessionElapsed(stats) {
  const started = Number(stats && stats.started_at)
  if (!Number.isFinite(started) || started <= 0) return ''
  const ended = Number(stats && stats.ended_at)
  const end = Number.isFinite(ended) && ended > 0 ? ended : Date.now() / 1000
  return compactDuration(Math.max(0, end - started) * 1000)
}

function ContextCard({ usage, lang, stats, showStats = true }) {
  const s = contextStats(usage)
  const hasAny = Boolean(s && (s.hasCtx || s.total > 0))
  // Session counters (turns / tool steps / elapsed) come from the plugin's own
  // /session-stats route, read from the profile's session store. Missing route
  // (older backend) or an unknown session just hides this row.
  const st = stats && stats.available !== false ? stats : null
  const statsText = showStats && st
    ? [
        tr(lang, 'stats.turns', Math.max(0, Math.round(Number(st.turns) || 0))),
        tr(lang, 'stats.steps', Math.max(0, Math.round(Number(st.steps) || 0))),
        sessionElapsed(st)
      ]
        .filter(Boolean)
        .join(' · ')
    : ''
  // Compactions of this conversation: the plugin counts them itself in
  // /session-stats (agent.log across the compression lineage); the host's
  // usage.compressions is only a fallback — take the larger of the two.
  // `compressions_source: "none"` means the route could not measure anything
  // (no logs, no summary rows), so it must not paint a fake 0 either.
  const statsCompressions =
    st && st.compressions_source !== 'none' ? parseCompressionCount(st.compressions) : null
  const hostCompressions = s ? s.compressions : null
  const compressions =
    statsCompressions === null && hostCompressions === null
      ? null
      : Math.max(statsCompressions ?? 0, hostCompressions ?? 0)
  // When only the state.db summary-row fallback has a number it can undercount
  // (in-place compaction overwrites the row), and when the oldest retained log
  // starts after the conversation did some compactions may have rotated out —
  // say so instead of claiming an exact count.
  const compressionsApprox =
    compressions !== null &&
    compressions > 0 &&
    Boolean(st) &&
    (st.compressions_source === 'summary' || st.compressions_partial === true) &&
    statsCompressions !== null &&
    statsCompressions >= (hostCompressions ?? 0)
  const compressionSpan =
    compressions !== null
      ? jsx('span', {
          style: { marginLeft: 'auto', whiteSpace: 'nowrap' },
          title: tr(
            lang,
            compressionsApprox ? 'ctx.compressionsApproxTip' : 'ctx.compressionsTip'
          ),
          children: compressionsApprox
            ? tr(lang, 'ctx.compressionsApprox', compressions)
            : tr(lang, 'ctx.compressions', compressions)
        })
      : null
  const color =
    s && s.hasCtx
      ? s.pct >= 90
        ? COLORS.error
        : s.pct >= 75
          ? COLORS.working
          : COLORS.idle
      : 'var(--ui-text-tertiary, #888)'
  const parts = []
  if (hasAny && usage) {
    if (Number.isFinite(Number(usage.input))) parts.push(`${tr(lang, 'ctx.tipIn')} ${compactNumber(usage.input)}`)
    if (Number.isFinite(Number(usage.output))) parts.push(`${tr(lang, 'ctx.tipOut')} ${compactNumber(usage.output)}`)
    if (typeof usage.cache_hit_pct === 'number' && Number.isFinite(usage.cache_hit_pct)) {
      parts.push(`${tr(lang, 'ctx.tipCache')} ${Math.round(usage.cache_hit_pct)}%`)
    }
    if (Number.isFinite(Number(usage.calls))) parts.push(`${tr(lang, 'ctx.tipCalls')} ${Math.round(Number(usage.calls))}`)
  }
  const muted = { fontSize: 11, color: 'var(--ui-text-tertiary, #888)' }
  return jsxs('div', {
    title: parts.length ? parts.join(' · ') : undefined,
    style: {
      flex: '0 0 auto',
      display: 'flex',
      flexDirection: 'column',
      gap: 6,
      padding: 10,
      borderRadius: 10,
      border: '1px solid var(--ui-border, rgba(127,127,127,0.25))',
      background: 'var(--ui-surface-1, rgba(127,127,127,0.06))'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 6 },
        children: [
          jsx('span', { style: { fontWeight: 600 }, children: tr(lang, 'ctx.title') }),
          jsx('span', {
            style: {
              marginLeft: 'auto',
              color,
              fontSize: 11,
              fontVariantNumeric: 'tabular-nums'
            },
            children: s && s.hasCtx ? `${s.estimated ? '~' : ''}${s.pct}%` : '—'
          })
        ]
      }),
      jsx('div', {
        style: {
          height: 6,
          borderRadius: 999,
          background: 'var(--ui-border, rgba(127,127,127,0.25))',
          overflow: 'hidden'
        },
        children: jsx('div', {
          style: {
            width: `${s && s.hasCtx ? s.pct : 0}%`,
            height: '100%',
            background: color,
            transition: 'width .3s ease'
          }
        })
      }),
      hasAny
        ? jsx('div', {
            style: {
              fontSize: 11,
              color: 'var(--ui-text-secondary, #aaa)',
              fontVariantNumeric: 'tabular-nums'
            },
            children: s.hasCtx
              ? `${s.estimated ? '~' : ''}${compactNumber(s.used)} / ${compactNumber(s.max)}`
              : '— / —'
          })
        : jsxs('div', {
            style: {
              ...muted,
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'baseline',
              gap: 8,
              fontVariantNumeric: 'tabular-nums'
            },
            children: [jsx('span', { children: tr(lang, 'ctx.empty') }), compressionSpan]
          }),
      hasAny
        ? jsxs('div', {
            style: {
              ...muted,
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'baseline',
              gap: 8,
              fontVariantNumeric: 'tabular-nums'
            },
            children: [
              jsx('span', { children: tr(lang, 'ctx.total', s.total ? compactNumber(s.total) : '—') }),
              // Compaction count shares the total row so the card gains no
              // extra line; hidden when neither the plugin's /session-stats
              // route nor the shell's usage payload carries it.
              compressionSpan
            ]
          })
        : null,
      statsText
        ? jsxs('div', {
            style: {
              display: 'flex',
              alignItems: 'center',
              gap: 6,
              borderTop: '1px solid var(--ui-border, rgba(127,127,127,0.2))',
              paddingTop: 6,
              fontSize: 11,
              fontVariantNumeric: 'tabular-nums'
            },
            children: [
              jsx('span', { style: { color: 'var(--ui-text-secondary, #aaa)' }, children: tr(lang, 'stats.title') }),
              jsx('span', {
                style: { marginLeft: 'auto', color: 'var(--ui-text-tertiary, #888)' },
                children: statsText
              })
            ]
          })
        : null
    ]
  })
}

/** Tab lead icon. The redesign's side panel draws a tab's hover ✕ over its
 *  LEADING ICON — a pane that declares no `tabLead` gets the ✕ painted on top
 *  of its label, which is how the rail's tab became a mis-click that closed
 *  the plugin. A 13px ring matches the codicons the built-in tabs use. */
function RailIcon() {
  return jsxs('svg', {
    width: 13,
    height: 13,
    viewBox: '0 0 16 16',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.5,
    strokeLinecap: 'round',
    style: { display: 'block', flex: '0 0 auto' },
    children: [
      jsx('circle', { cx: 8, cy: 8, r: 5.4 }),
      jsx('circle', { cx: 8, cy: 8, r: 1.9, fill: 'currentColor', stroke: 'none' })
    ]
  })
}

function Dot({ color, pulse }) {
  return jsx('span', {
    style: {
      width: 8,
      height: 8,
      borderRadius: 999,
      background: color,
      boxShadow: `0 0 8px ${color}`,
      display: 'inline-block',
      flex: '0 0 auto',
      animation: pulse ? 'railPulse 1.4s ease-in-out infinite' : 'none'
    }
  })
}

/** Inline SVG art for the code-drawn avatar: one small layer set per state.
 *  Drawn inline (no asset file, no route) so the default avatar needs zero
 *  media and still reads as "working" at a glance. */
function avatarArt(st, color) {
  const ring = (props, key) =>
    jsx('circle', { cx: 60, cy: 60, r: 46, fill: 'none', ...props }, key)
  if (st === 'thinking') {
    return [0, 1, 2].map(i =>
      jsx('circle', {
        cx: 46 + i * 14,
        cy: 98,
        r: 3.2,
        fill: color,
        style: {
          animation: 'railDots 1.2s ease-in-out infinite',
          animationDelay: `${(i * 0.16).toFixed(2)}s`,
          transformBox: 'fill-box',
          transformOrigin: 'center'
        }
      }, i)
    )
  }
  if (st === 'working') {
    return [ring({
      stroke: color,
      strokeWidth: 3,
      strokeLinecap: 'round',
      strokeDasharray: '72 217',
      style: { animation: 'railSpin 1.6s linear infinite', transformOrigin: '60px 60px' }
    }, 'ring')]
  }
  if (st === 'creating') {
    return [ring({
      stroke: color,
      strokeWidth: 2.5,
      strokeLinecap: 'round',
      strokeDasharray: '34 255',
      style: {
        animation: 'railFlow 2.4s ease-in-out infinite, railSpin 5s linear infinite',
        transformOrigin: '60px 60px'
      }
    }, 'ring')]
  }
  if (st === 'milestone') {
    const stars = [[30, 32, 7], [90, 40, 5], [44, 90, 4.5]]
    return stars.map(([cx, cy, s], i) =>
      jsx('path', {
        d: `M${cx} ${cy - s}L${cx + s * 0.32} ${cy - s * 0.32}L${cx + s} ${cy}L${cx + s * 0.32} ${cy + s * 0.32}L${cx} ${cy + s}L${cx - s * 0.32} ${cy + s * 0.32}L${cx - s} ${cy}L${cx - s * 0.32} ${cy - s * 0.32}Z`,
        fill: color,
        style: {
          animation: 'railTwinkle 1.8s ease-in-out infinite',
          animationDelay: `${(i * 0.3).toFixed(2)}s`,
          transformBox: 'fill-box',
          transformOrigin: 'center'
        }
      }, i)
    )
  }
  if (st === 'done') {
    return [
      ring({ stroke: color, strokeWidth: 2, strokeOpacity: 0.35 }, 'ring'),
      jsx('path', {
        d: 'M38 62 L54 78 L84 44',
        fill: 'none',
        stroke: color,
        strokeWidth: 3.5,
        strokeLinecap: 'round',
        strokeLinejoin: 'round',
        style: {
          animation: 'railSettle .5s ease-out both',
          transformBox: 'fill-box',
          transformOrigin: 'center'
        }
      }, 'check')
    ]
  }
  if (st === 'error') {
    return [ring({ stroke: color, strokeWidth: 2, strokeOpacity: 0.5, strokeDasharray: '10 8' }, 'ring')]
  }
  // idle: slow breathing halo
  return [ring({
    stroke: color,
    strokeWidth: 2,
    strokeOpacity: 0.5,
    style: {
      animation: 'railBreathe 4s ease-in-out infinite',
      transformBox: 'fill-box',
      transformOrigin: 'center'
    }
  }, 'ring')]
}

/** Code-drawn avatar: works with zero media files, follows the theme.
 *  `state` picks the motion: breathing halo (idle), pulsing dots (thinking),
 *  spinning arc (working), flowing arc (creating), twinkling stars
 *  (milestone), a settled check (done) and a one-shot shake (error). The
 *  `rail-avatar` class lets the stylesheet drop every animation under
 *  prefers-reduced-motion. */
function BuiltinAvatar({ color, name, state }) {
  const st = PREVIEW_STATES.includes(state) ? state : 'idle'
  const initial = Array.from(String(name || 'H').trim())[0] || 'H'
  const moving = st === 'thinking' || st === 'working' || st === 'creating'
  return jsxs('div', {
    className: 'rail-avatar',
    style: {
      position: 'relative',
      width: '100%',
      maxWidth: 260,
      margin: '0 auto',
      aspectRatio: '1 / 1',
      borderRadius: 12,
      overflow: 'hidden',
      border: `1px solid ${color}55`,
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      background: `radial-gradient(circle at 30% 25%, ${color}55 0%, transparent 62%), var(--ui-surface-2, rgba(127,127,127,0.12))`,
      // Decorative: no pointer target, so Chrome's "download video" strip never shows.
      pointerEvents: 'none'
    },
    children: [
      jsx('svg', {
        viewBox: '0 0 120 120',
        'aria-hidden': true,
        focusable: 'false',
        style: { position: 'absolute', inset: 0, width: '100%', height: '100%' },
        children: avatarArt(st, color)
      }),
      jsx('span', {
        style: {
          position: 'relative',
          fontSize: 34,
          fontWeight: 700,
          letterSpacing: 1,
          color,
          textShadow: `0 0 22px ${color}aa`,
          animation:
            st === 'error'
              ? 'railShake .6s ease-in-out 1'
              : moving
                ? 'railPulse 2s ease-in-out infinite'
                : 'none'
        },
        children: initial
      })
    ]
  })
}

/** media avatar with a fallback chain: video → poster → builtin. */
function Avatar({ ui, state, color, name, media: mediaOverride }) {
  // An override comes from the live /sets lookup and wins over the (possibly
  // stale) `ui` block written by the agent half — switching a look must not
  // wait for the next agent turn to rewrite state.json.
  const media = mediaOverride || (ui.media && ui.media[state]) || {}
  const key = `${media.video || ''}|${media.poster || ''}`
  const [videoFailed, setVideoFailed] = useState(false)
  const [posterFailed, setPosterFailed] = useState(false)
  const [videoOk, setVideoOk] = useState(true)
  // Early requests can lose the auth race (the desktop ticket is not attached
  // yet when the pane paints). Without a retry the first failure sticks until
  // the state changes, which reads as "no video while idle".
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    setVideoFailed(false)
    setPosterFailed(false)
    setVideoOk(true)
    setAttempt(0)
  }, [key])

  if (!mediaOverride && ui.avatar !== 'media') {
    return jsx(BuiltinAvatar, { color, name, state })
  }

  const mediaStyle = {
    width: '100%',
    maxWidth: 260,
    margin: '0 auto',
    aspectRatio: '1 / 1',
    objectFit: 'cover',
    borderRadius: 12,
    display: 'block',
    background: 'var(--ui-surface-2, rgba(127,127,127,0.12))',
    border: `1px solid ${color}55`,
    pointerEvents: 'none'
  }

  // Bump a cache-busting param on retry: a failed response can otherwise be
  // replayed from cache and the retry would look like another failure.
  const bust = u => (attempt ? u + (u.includes('?') ? '&' : '?') + 'r=' + attempt : u)

  if (media.video && !videoFailed) {
    return jsx('video', {
      key: `${media.video}#${attempt}`,
      src: bust(asset(media.video)),
      poster: media.poster ? bust(asset(media.poster)) : undefined,
      autoPlay: true,
      muted: true,
      loop: true,
      playsInline: true,
      preload: 'auto',
      disablePictureInPicture: true,
      ref: el => {
        if (!el) return
        // React only sets the muted prop object; some autoplay policies still
        // read it as "audible" and block playback, leaving the poster frozen.
        el.muted = true
        const p = el.play && el.play()
        if (p && p.catch) p.catch(() => {})
      },
      onError: () => {
        if (attempt < 3) setTimeout(() => setAttempt(a => a + 1), 700 * (attempt + 1))
        else setVideoFailed(true)
      },
      style: mediaStyle
    })
  }

  if (media.poster && !posterFailed) {
    return jsx('img', {
      src: bust(asset(media.poster)),
      alt: '',
      onError: () => setPosterFailed(true),
      style: mediaStyle
    })
  }

  return jsx(BuiltinAvatar, { color, name, state })
}

/* ── 形象套（Looks）──────────────────────────────────────────────────────
   一套 = 一个形象/服饰的 5 个状态视频。面板从侧栏打开，用右侧抽屉铺开，
   不受 280px 栏宽限制。所有改动都走 ctx.rest，改完重拉清单 + 让侧栏重拉
   /state，头像立刻跟着换。 */
const STATE5 = ['idle', 'thinking', 'working', 'creating', 'milestone']
const STATE_EXTRA = ['done', 'error']

// Same yardstick as the backend's `complete`: a slot counts only when its
// video is present (a poster-only slot does not).
const extraSlotCount = set =>
  STATE_EXTRA.filter(s => set.states && set.states[s] && set.states[s].video).length

// Badge text under a look row: "5/5" when complete, "+N" for optional slots.
// Built by joining parts so an incomplete set never gets a leading space.
const lookSetBadge = set => {
  const extra = extraSlotCount(set)
  return [set.complete ? '5/5' : '', extra ? `+${extra}` : ''].filter(Boolean).join(' ')
}

// Resolve the active look's media entry for one state. null means "no active
// look" so Avatar falls back to ui.media (the legacy media_dir/media_map path).
// done / error are optional slots: use their own file when present, else borrow
// idle per kind (video and poster fall back independently, matching the
// backend's per-kind fallback).
const lookMediaFor = (looks, st) => {
  const activeId = looks && looks.active
  const set = activeId && Array.isArray(looks.sets) ? looks.sets.find(s => s.id === activeId) : null
  if (!set) return null
  const states = set.states || {}
  // An unknown state falls back to the idle clip, not to the code-drawn
  // avatar: a newer host state must keep showing the user's look.
  const known = PREVIEW_STATES.includes(st) ? st : 'idle'
  const own = states[known] || {}
  const idle = states.idle || {}
  const optional = STATE_EXTRA.includes(known)
  const videoKey = own.video ? known : (optional && idle.video ? 'idle' : null)
  const posterKey = own.poster ? known : (optional && idle.poster ? 'idle' : null)
  const base = `/api/plugins/hermes-status-rail/media/${set.id}`
  return {
    video: videoKey ? `${base}/${videoKey}?kind=video` : null,
    poster: posterKey ? `${base}/${posterKey}?kind=poster` : null
  }
}

function SetsPanel({ open, onClose, lang, onChanged }) {
  const [info, setInfo] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState('')
  const [renaming, setRenaming] = useState('')
  const [draft, setDraft] = useState('')
  // Own flag, not the shared `busy` key: the sample pack download takes seconds
  // and any other click in the drawer would otherwise clear "downloading…".
  const [sampleBusy, setSampleBusy] = useState(false)

  const load = () => {
    rest('/sets')
      .then(d => {
        setInfo(d)
        setErr('')
      })
      .catch(e => setErr(String((e && e.message) || e)))
  }

  useEffect(() => {
    if (open) load()
  }, [open])

  if (!open) return null

  const sets = info && Array.isArray(info.sets) ? info.sets : []
  const activeId = info ? info.active : null
  const rotate = (info && info.rotate) || { mode: 'manual', every_min: 360 }
  const active = sets.find(s => s.id === activeId) || sets[0] || null
  // Looks the user excluded from the clock; auto rotate cycles this pool only.
  const poolCount = sets.filter(s => s.rotate !== false).length
  // One-click sample pack. An older backend sends no `sample` block — the row
  // then keeps just the plain zip link it had before.
  const sample = info && info.sample && typeof info.sample === 'object' ? info.sample : null
  const sampleUrl = (sample && typeof sample.url === 'string' && sample.url) || SAMPLE_PACK_URL

  const run = (key, fn) => {
    setBusy(key)
    setErr('')
    Promise.resolve()
      .then(fn)
      .then(() => {
        load()
        if (onChanged) onChanged()
      })
      .catch(e => setErr(String((e && e.message) || e)))
      .then(() => setBusy(cur => (cur === key ? '' : cur)))
  }

  const installSample = () => {
    if (sampleBusy) return
    setSampleBusy(true)
    setErr('')
    rest('/sample-pack', { method: 'POST', timeoutMs: 120000 })
      .then(() => {
        load()
        if (onChanged) onChanged()
      })
      .catch(e => setErr(String((e && e.message) || e)))
      .then(() => setSampleBusy(false))
  }

  const upload = (setId, state, kind, file) => {
    if (!file) return
    run(`${setId}-${state}-${kind}`, () =>
      file.arrayBuffer().then(bytes =>
        rest(`/sets/${setId}/media/${state}?kind=${kind}`, {
          method: 'POST',
          upload: {
            filename: file.name || (kind === 'video' ? 'clip.mp4' : 'poster.jpg'),
            contentType: file.type || (kind === 'video' ? 'video/mp4' : 'image/jpeg'),
            bytes
          }
        })
      )
    )
  }

  // First frame of the clip, grabbed in the renderer. Users pick one video file;
  // the poster is an implementation detail, not something they should upload.
  const grabPoster = file =>
    new Promise(resolve => {
      let url = ''
      let settled = false
      const finish = blob => {
        if (settled) return
        settled = true
        try {
          if (url) URL.revokeObjectURL(url)
        } catch (e) {}
        resolve(blob)
      }
      try {
        url = URL.createObjectURL(file)
      } catch (e) {
        return finish(null)
      }
      const v = document.createElement('video')
      v.preload = 'auto'
      v.muted = true
      v.playsInline = true
      v.src = url
      v.onloadedmetadata = () => {
        // Nudge past frame 0: some encoders put a blank frame there.
        try {
          v.currentTime = Math.min(0.12, (v.duration || 1) * 0.04)
        } catch (e) {}
      }
      v.onseeked = () => {
        try {
          const c = document.createElement('canvas')
          c.width = v.videoWidth || 512
          c.height = v.videoHeight || 512
          c.getContext('2d').drawImage(v, 0, 0, c.width, c.height)
          c.toBlob(b => finish(b), 'image/jpeg', 0.86)
        } catch (e) {
          finish(null)
        }
      }
      v.onerror = () => finish(null)
      setTimeout(() => finish(null), 6000)
    })

  // One file in, video + auto cover out. A failed grab only costs the poster:
  // the clip still plays, it just starts without a placeholder.
  const uploadVideo = (setId, state, file) => {
    if (!file) return
    run(`${setId}-${state}-video`, async () => {
      const bytes = await file.arrayBuffer()
      await rest(`/sets/${setId}/media/${state}?kind=video`, {
        method: 'POST',
        upload: {
          filename: file.name || 'clip.mp4',
          contentType: file.type || 'video/mp4',
          bytes
        }
      })
      const poster = await grabPoster(file)
      if (!poster) return
      await rest(`/sets/${setId}/media/${state}?kind=poster`, {
        method: 'POST',
        upload: {
          filename: 'poster.jpg',
          contentType: 'image/jpeg',
          bytes: await poster.arrayBuffer()
        }
      })
    })
  }

  const pill = (label, onClick, opts = {}) =>
    jsx('button', {
      type: 'button',
      onClick,
      title: opts.title || undefined,
      disabled: Boolean(opts.disabled),
      style: {
        font: 'inherit',
        fontSize: 11,
        padding: '3px 9px',
        borderRadius: 999,
        cursor: opts.disabled ? 'default' : 'pointer',
        opacity: opts.disabled ? 0.4 : 1,
        border: `1px solid ${opts.accent || 'var(--ui-border, rgba(127,127,127,.3))'}`,
        background: opts.solid ? 'var(--ui-surface-2, rgba(127,127,127,.14))' : 'transparent',
        color: opts.accent || 'var(--ui-text-secondary, #aaa)',
        whiteSpace: 'nowrap'
      },
      children: label
    })

  const mediaUrl = (setId, state, kind) =>
    `/api/plugins/${PLUGIN_ID}/media/${setId}/${state}?kind=${kind}`

  const thumb = (set, state) => {
    const has = (set.states && set.states[state]) || {}
    if (has.poster) {
      return jsx('img', {
        src: mediaUrl(set.id, state, 'poster'),
        alt: '',
        style: {
          width: 40,
          height: 40,
          borderRadius: 8,
          objectFit: 'cover',
          flex: '0 0 auto',
          border: '1px solid var(--ui-border, rgba(127,127,127,.25))'
        }
      })
    }
    return jsx('div', {
      style: {
        width: 40,
        height: 40,
        borderRadius: 8,
        flex: '0 0 auto',
        border: '1px dashed var(--ui-border, rgba(127,127,127,.35))',
        background: has.video ? `${COLORS[state] || '#888'}22` : 'transparent',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        fontSize: 11,
        color: has.video ? COLORS[state] || '#888' : 'var(--ui-text-tertiary, #888)'
      },
      children: has.video ? '✓' : '—'
    })
  }

  const stateRow = (set, state) => {
    const has = (set.states && set.states[state]) || {}
    const key = `${set.id}-${state}`
    const upV = busy === `${key}-video`
    const upP = busy === `${key}-poster`
    return jsxs(
      'div',
      {
        style: {
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          padding: '7px 0',
          borderTop: '1px solid var(--ui-border, rgba(127,127,127,.14))'
        },
        children: [
          // The cover is auto-grabbed from the clip; tapping the thumbnail is
          // the optional escape hatch for a clip whose first frame is ugly.
          jsx('label', {
            title: tr(lang, 'sets.poster'),
            style: { cursor: 'pointer', flex: '0 0 auto', display: 'block', lineHeight: 0 },
            children: [
              thumb(set, state),
              jsx('input', {
                type: 'file',
                accept: 'image/jpeg,image/png,image/webp',
                style: { display: 'none' },
                onChange: e => {
                  const f = e.target.files && e.target.files[0]
                  e.target.value = ''
                  upload(set.id, state, 'poster', f)
                }
              })
            ]
          }),
          jsxs('div', {
            style: { flex: '1 1 auto', minWidth: 0 },
            children: [
              jsx('div', { style: { fontSize: 12, fontWeight: 600 }, children: tr(lang, `state.${state}`) }),
              jsx('div', {
                style: { fontSize: 10, color: 'var(--ui-text-tertiary, #888)' },
                children: has.video ? (has.poster ? 'video + poster' : 'video') : has.poster ? 'poster' : '—'
              })
            ]
          }),
          jsx('label', {
            style: {
              fontSize: 11,
              padding: '3px 9px',
              borderRadius: 999,
              cursor: 'pointer',
              border: `1px solid ${has.video ? 'var(--ui-border, rgba(127,127,127,.3))' : (COLORS[state] || '#888') + '66'}`,
              color: has.video ? 'var(--ui-text-secondary, #aaa)' : COLORS[state] || '#aaa',
              whiteSpace: 'nowrap'
            },
            children: [
              upV ? tr(lang, 'sets.uploading') : tr(lang, 'sets.video'),
              jsx('input', {
                type: 'file',
                accept: 'video/mp4,video/webm',
                style: { display: 'none' },
                onChange: e => {
                  const f = e.target.files && e.target.files[0]
                  e.target.value = ''
                  uploadVideo(set.id, state, f)
                }
              })
            ]
          }),
          has.video || has.poster
            ? pill('✕', () => {
                if (has.video) run(`${key}-video`, () => rest(`/sets/${set.id}/media/${state}?kind=video`, { method: 'DELETE' }))
                if (has.poster) run(`${key}-poster`, () => rest(`/sets/${set.id}/media/${state}?kind=poster`, { method: 'DELETE' }))
              }, { disabled: Boolean(busy) })
            : null
        ]
      },
      state
    )
  }

  const setRow = set =>
    jsxs(
      'div',
      {
        style: {
          display: 'flex',
          alignItems: 'center',
          gap: 6,
          padding: '7px 9px',
          borderRadius: 10,
          border: `1px solid ${set.id === activeId ? (COLORS.idle + '55') : 'var(--ui-border, rgba(127,127,127,.22))'}`,
          background: set.id === activeId ? 'var(--ui-surface-2, rgba(127,127,127,.10))' : 'transparent'
        },
        children: [
          renaming === set.id
            ? jsx('input', {
                autoFocus: true,
                value: draft,
                onChange: e => setDraft(e.target.value),
                onKeyDown: e => {
                  if (e.key === 'Enter') {
                    run(`rename-${set.id}`, () => rest(`/sets/${set.id}`, { method: 'PATCH', body: { name: draft.trim() || set.name } }))
                    setRenaming('')
                  } else if (e.key === 'Escape') setRenaming('')
                },
                style: {
                  flex: '1 1 auto',
                  minWidth: 0,
                  font: 'inherit',
                  fontSize: 12,
                  padding: '3px 7px',
                  borderRadius: 7,
                  border: '1px solid var(--ui-border, rgba(127,127,127,.35))',
                  background: 'var(--ui-surface-1, rgba(127,127,127,.08))',
                  color: 'var(--ui-text-primary, inherit)'
                }
              })
            : jsxs('div', {
                style: {
                  flex: '1 1 auto',
                  minWidth: 0,
                  opacity: set.rotate === false ? 0.55 : 1
                },
                children: [
                  jsx('div', {
                    style: {
                      fontSize: 12,
                      fontWeight: 600,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap'
                    },
                    children: set.name || set.id
                  }),
                  jsx('div', {
                    style: { fontSize: 10, color: 'var(--ui-text-tertiary, #888)' },
                    children: set.id === activeId ? tr(lang, 'sets.active') : lookSetBadge(set)
                  })
                ]
              }),
          renaming === set.id
            ? pill('✓', () => {
                run(`rename-${set.id}`, () => rest(`/sets/${set.id}`, { method: 'PATCH', body: { name: draft.trim() || set.name } }))
                setRenaming('')
              })
            : [
                pill(set.rotate === false ? tr(lang, 'sets.excluded') : tr(lang, 'sets.inRotation'),
                  () => run(`rot-${set.id}`, () =>
                    rest(`/sets/${set.id}/rotate`, { method: 'PUT', body: { enabled: set.rotate === false } })
                  ),
                  set.rotate === false ? {} : { accent: COLORS.idle }
                ),
                set.id === activeId
                  ? null
                  : pill(tr(lang, 'sets.use'), () =>
                      run(`use-${set.id}`, async () => {
                        await rest('/sets/active', { method: 'PUT', body: { id: set.id } })
                        // Picking a look by hand means "show this one now": leaving
                        // rotation on would move away from it at the next slot.
                        if (rotate.mode === 'interval') {
                          await rest('/sets/rotate', {
                            method: 'PUT',
                            body: { mode: 'manual', every_min: rotate.every_min || 360 }
                          })
                        }
                      })
                    ),
                pill('✎', () => {
                  setRenaming(set.id)
                  setDraft(set.name || set.id)
                }),
                pill('✕', () => {
                  if (window.confirm(tr(lang, 'sets.confirm'))) {
                    run(`del-${set.id}`, () => rest(`/sets/${set.id}`, { method: 'DELETE' }))
                  }
                })
              ]
        ]
      },
      set.id
    )

  const rotateRow = () =>
    jsxs('div', {
      style: { display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' },
      children: [
        jsx('span', { style: { fontSize: 11, color: 'var(--ui-text-tertiary, #888)' }, children: tr(lang, 'sets.rotate') }),
        pill(tr(lang, 'sets.rotate'), () =>
          run('rot-auto', () => rest('/sets/rotate', { method: 'PUT', body: { mode: 'interval', every_min: rotate.every_min || 360 } }))
        , rotate.mode === 'interval' ? { accent: COLORS.idle, solid: true } : {}),
        pill(tr(lang, 'sets.manual'), () =>
          run('rot-manual', () => rest('/sets/rotate', { method: 'PUT', body: { mode: 'manual', every_min: rotate.every_min || 360 } }))
        , rotate.mode !== 'interval' ? { accent: COLORS.idle, solid: true } : {}),
        rotate.mode === 'interval'
          ? jsxs('span', {
              style: { display: 'flex', alignItems: 'center', gap: 4, fontSize: 11, color: 'var(--ui-text-tertiary, #888)' },
              children: [
                jsx('span', { children: tr(lang, 'sets.every') }),
                jsx('input', {
                  type: 'number',
                  min: 1,
                  max: 10080,
                  defaultValue: rotate.every_min || 360,
                  onBlur: e => {
                    const v = Math.max(1, Math.min(10080, Math.round(Number(e.target.value) || 360)))
                    if (v !== rotate.every_min) run('rot-min', () => rest('/sets/rotate', { method: 'PUT', body: { mode: 'interval', every_min: v } }))
                  },
                  style: {
                    width: 54,
                    font: 'inherit',
                    fontSize: 11,
                    padding: '2px 6px',
                    borderRadius: 7,
                    border: '1px solid var(--ui-border, rgba(127,127,127,.3))',
                    background: 'var(--ui-surface-1, rgba(127,127,127,.08))',
                    color: 'var(--ui-text-primary, inherit)'
                  }
                }),
                jsx('span', { children: tr(lang, 'sets.minutes') })
              ]
            })
          : null,
        sets.length
          ? jsx('span', {
              style: { fontSize: 10.5, color: 'var(--ui-text-tertiary, #888)' },
              children: `${tr(lang, 'sets.pool')} ${poolCount}/${sets.length}`
            })
          : null,
        poolCount === 0
          ? jsx('div', {
              style: { flexBasis: '100%', fontSize: 10.5, color: '#e0a33a', lineHeight: 1.4 },
              children: tr(lang, 'sets.allExcluded')
            })
          : null
      ]
    })

  return jsxs('div', {
    style: {
      position: 'fixed',
      inset: 0,
      zIndex: 9998,
      background: 'rgba(0,0,0,.42)',
      display: 'flex',
      justifyContent: 'flex-end'
    },
    onClick: e => {
      if (e.target === e.currentTarget) onClose()
    },
    children: jsxs('div', {
      style: {
        width: 'min(420px, 94vw)',
        height: '100%',
        // --ui-bg does not exist in the theme; elevated/editor are the real
        // surface tokens. Hard-coding a dark fallback made dark text unreadable
        // on light themes.
        background: 'var(--ui-bg-elevated, var(--ui-bg-editor, var(--ui-surface-background, #1b1f27)))',
        color: 'var(--ui-text-primary, inherit)',
        borderLeft: '1px solid var(--ui-border, rgba(127,127,127,.25))',
        boxShadow: '-16px 0 40px -20px rgba(0,0,0,.6)',
        display: 'flex',
        flexDirection: 'column',
        fontSize: 12,
        overflow: 'hidden'
      },
      children: [
        jsxs('div', {
          style: {
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            padding: '14px 16px 10px',
            flex: '0 0 auto'
          },
          children: [
            jsx('span', { style: { fontWeight: 650, fontSize: 14 }, children: tr(lang, 'sets.title') }),
            jsx('span', {
              style: { marginLeft: 'auto' },
              children: pill('✕', onClose)
            })
          ]
        }),
        jsxs('div', {
          style: {
            flex: '1 1 auto',
            overflowY: 'auto',
            padding: '0 16px 20px',
            display: 'flex',
            flexDirection: 'column',
            gap: 10
          },
          children: [
            err
              ? jsx('div', {
                  style: {
                    fontSize: 11,
                    color: '#ff5d5d',
                    border: '1px solid #ff5d5d55',
                    background: '#ff5d5d14',
                    borderRadius: 8,
                    padding: '6px 9px',
                    wordBreak: 'break-word'
                  },
                  children: err
                })
              : null,
            jsx('div', {
              style: { fontSize: 10.5, color: 'var(--ui-text-tertiary, #888)', lineHeight: 1.5 },
              children: tr(lang, 'sets.hint')
            }),
            jsxs('div', {
              style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' },
              children: [
                sample
                  ? pill(
                      sampleBusy
                        ? tr(lang, 'sets.sampleBusy')
                        : tr(lang, sample.installed ? 'sets.sampleAgain' : 'sets.sampleGet'),
                      installSample,
                      { accent: COLORS.idle, disabled: sampleBusy }
                    )
                  : null,
                jsx('a', {
                  href: sampleUrl,
                  target: '_blank',
                  rel: 'noopener noreferrer',
                  style: { fontSize: 11, color: COLORS.idle, textDecoration: 'none' },
                  children: tr(lang, 'sets.sample')
                }),
                sample && sample.installed
                  ? jsx('span', {
                      style: { fontSize: 10.5, color: 'var(--ui-text-tertiary, #888)' },
                      children: tr(lang, 'sets.sampleReady')
                    })
                  : null
              ]
            }),
            sets.length
              ? jsx('div', { style: { display: 'flex', flexDirection: 'column', gap: 6 }, children: sets.map(setRow) })
              : jsx('div', {
                  style: { fontSize: 11.5, color: 'var(--ui-text-tertiary, #888)', padding: '10px 0' },
                  children: tr(lang, 'sets.empty')
                }),
            jsx('div', {
              style: { display: 'flex', gap: 6 },
              children: pill('+ ' + tr(lang, 'sets.new'), () =>
                run('new', () => rest('/sets', { method: 'POST', body: { name: '' } }))
              , { accent: COLORS.idle })
            }),
            rotateRow(),
            active
              ? jsxs('div', {
                  style: { marginTop: 4 },
                  children: [
                    jsxs('div', {
                      style: {
                        fontSize: 10.5,
                        color: 'var(--ui-text-tertiary, #888)',
                        padding: '8px 0 2px',
                        letterSpacing: 0.3
                      },
                      children: [tr(lang, 'sets.files'), ' · ', active.name || active.id]
                    }),
                    jsx('div', { children: STATE5.map(s => stateRow(active, s)) }),
                    jsx('div', {
                      style: {
                        fontSize: 10.5,
                        color: 'var(--ui-text-tertiary, #888)',
                        padding: '8px 0 2px',
                        letterSpacing: 0.3
                      },
                      children: tr(lang, 'sets.optional')
                    }),
                    jsx('div', { children: STATE_EXTRA.map(s => stateRow(active, s)) })
                  ]
                })
              : null
          ]
        })
      ]
    })
  })
}

function EmmaRail() {
  const data = useValue($rail)
  const [, setTick] = useState(0)
  const focused = useValue(host.state.focusedSessionId)
  const gateway = useValue(host.state.gateway)
  // Capability probe: shells without focusedUsage can't paint the meter, so the
  // Context card is not offered at all there (instead of a permanently empty
  // card). The fallback atom keeps the hook call order stable.
  const hasUsage = Boolean(host && host.state && host.state.focusedUsage)
  const usageAtom = (hasUsage && host.state.focusedUsage) || NO_USAGE
  const usage = useValue(usageAtom)
  // The session store keys rows by the STORED id (local-…); focusedSessionId is
  // the gateway's short runtime id (8 hex) and never matches a state.db row.
  const storedAtom = (host && host.state && host.state.focusedStoredSessionId) || NO_USAGE
  const focusedStored = useValue(storedAtom)
  const sid = focused || ''
  const storedSid = focusedStored || ''

  // Session counters (turns / tool steps / elapsed) for the Context card.
  // Fetched from the plugin's own backend route, keyed to the focused session's
  // STORED id only — a shell without focusedStoredSessionId simply hides the
  // row instead of firing a request that can never match a session row.
  const [stats, setStats] = useState(null)
  const show = (data && data.ui && data.ui.show) || {}
  const showContext = show.context !== false && hasUsage
  const showStats = show.stats !== false
  const showPreview = show.preview !== false
  const showPlan = show.plan !== false
  const showHistory = show.history !== false
  useEffect(() => {
    // Clear the previous session's numbers first: switching sessions must not
    // show the old counts while the new request is in flight.
    setStats(null)
    // The route also supplies the plugin-counted compaction figure, so keep
    // polling while the Context card is shown even if the session row itself
    // is switched off (showStats only hides that row).
    if (!storedSid || !showContext) {
      return
    }
    let alive = true
    const load = () => {
      rest('/session-stats?session_id=' + encodeURIComponent(storedSid))
        .then(d => {
          if (alive) setStats(d && d.available ? d : null)
        })
        .catch(() => {
          if (alive) setStats(null)
        })
    }
    load()
    const timer = setInterval(load, 5000)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [storedSid, showContext])

  // Re-render every second so the TTL rules follow the clock.
  useEffect(() => {
    const beat = setInterval(() => setTick(x => x + 1), 1000)
    return () => clearInterval(beat)
  }, [])

  const [preview, setPreview] = useState(null)
  const [setsOpen, setSetsOpen] = useState(false)
  // Live look list. state.json's `ui` block is written by the agent half, so it
  // only catches up after an agent turn — switching a look must not wait for
  // that. /sets reads index.json on every call.
  const [looks, setLooks] = useState(null)

  // Poll the look list a bit slower than /state: it scans a few files server-side.
  useEffect(() => {
    let alive = true
    const load = () => {
      rest('/sets')
        .then(d => {
          if (alive) setLooks(d)
        })
        .catch(() => {})
    }
    load()
    const timer = setInterval(load, 3000)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [])
  const now = Date.now()
  const liveState = data ? effectiveState(data, now) : 'idle'
  const state = preview || liveState
  const ui = (data && data.ui) || DEFAULT_UI
  const lang = ui.language || detectLang()
  const color = COLORS[state] || COLORS.idle
  const label = tr(lang, `state.${state}`)
  const busy = state === 'thinking' || state === 'working' || state === 'creating'
  const live = Boolean(data && data.live) && liveState !== 'idle'

  // tasks_by_session / tasks_owner are keyed by the STORED id (the hooks'
  // session_id); matching on the runtime id made every plan look "borrowed"
  // and age out after 10 minutes (overnight → no task card, no progress bar).
  const plan = data ? planFor(data, storedSid || sid) : { tasks: [], at: '', own: true }
  const stateAge = data ? now - ts(data.updated) : 0
  const tasks = planVisible(plan, state, now, stateAge)
  const total = tasks.length
  const done = tasks.filter(x => x.done).length
  const allDone = total > 0 && done === total
  const pct = total ? Math.round((done / total) * 100) : 0
  const history = (data && Array.isArray(data.history) ? data.history : []).slice(0, 4)
  const name = ui.name || (data && data.display_name) || DEFAULT_UI.name
  const tagline = ui.tagline === undefined ? DEFAULT_UI.tagline : ui.tagline
  const action = (data && data.task) || ''

  // Resolve media from the live look list. Returning null means "fall back to
  // ui.media" (the legacy media_dir/media_map path).
  const mediaFor = st => lookMediaFor(looks, st)

  return jsxs('div', {
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 10,
      height: '100%',
      // The pane can be dragged wide (or land in a shared side panel): keep the
      // column at a readable width instead of letting every child stretch to
      // the container. A 1065px-wide pane used to paint a 1065px avatar.
      width: '100%',
      maxWidth: 420,
      margin: '0 auto',
      padding: 12,
      boxSizing: 'border-box',
      overflow: 'hidden',
      color: 'var(--ui-text-primary, inherit)',
      fontSize: 12
    },
    children: [
      jsx('style', {
        children:
          '@keyframes railPulse{0%,100%{opacity:1}50%{opacity:.35}}' +
          '@keyframes railSpin{to{transform:rotate(360deg)}}' +
          '@keyframes railBreathe{0%,100%{opacity:.25;transform:scale(.94)}50%{opacity:.7;transform:scale(1.02)}}' +
          '@keyframes railDots{0%,80%,100%{opacity:.25;transform:translateY(0)}40%{opacity:1;transform:translateY(-3px)}}' +
          '@keyframes railFlow{0%{stroke-dashoffset:0}50%{stroke-dashoffset:-144.5}100%{stroke-dashoffset:-289}}' +
          '@keyframes railTwinkle{0%,100%{opacity:.15;transform:scale(.7)}50%{opacity:1;transform:scale(1.15)}}' +
          '@keyframes railSettle{0%{opacity:0;transform:scale(.6)}100%{opacity:1;transform:scale(1)}}' +
          '@keyframes railShake{0%,100%{transform:translateX(0)}20%{transform:translateX(-3px)}40%{transform:translateX(3px)}60%{transform:translateX(-2px)}80%{transform:translateX(2px)}}' +
          '@media (prefers-reduced-motion: reduce){.rail-avatar *{animation:none !important}}'
      }),

      // Name row
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 6, flex: '0 0 auto' },
        children: [
          jsx('span', { style: { fontWeight: 600, fontSize: 13 }, children: name }),
          tagline
            ? jsx('span', {
                style: { color: 'var(--ui-text-tertiary, #888)', fontSize: 11 },
                children: `· ${tagline}`
              })
            : null,
          jsx('button', {
            type: 'button',
            onClick: () => {
              try {
                if (typeof haptic === 'function') haptic('tap')
              } catch (e) {}
              setSetsOpen(true)
            },
            title: tr(lang, 'sets.manage'),
            style: {
              marginLeft: 'auto',
              font: 'inherit',
              fontSize: 10.5,
              padding: '1px 8px',
              borderRadius: 999,
              cursor: 'pointer',
              border: '1px solid var(--ui-border, rgba(127,127,127,.3))',
              background: 'transparent',
              color: 'var(--ui-text-tertiary, #888)',
              whiteSpace: 'nowrap'
            },
            children: tr(lang, 'sets.manage')
          })
        ]
      }),

      // Avatar
      jsx('div', {
        style: { position: 'relative', flex: '0 0 auto' },
        children: jsx(Avatar, { ui, state, color, name, media: mediaFor(state) })
      }),

      // State row
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 6, flex: '0 0 auto' },
        children: [
          jsx(Dot, { color, pulse: busy }),
          jsx('span', { style: { fontWeight: 600, color }, children: label }),
          preview
            ? jsx('span', {
                style: { marginLeft: 'auto', fontSize: 10, color: 'var(--ui-text-tertiary, #888)' },
                children: tr(lang, 'preview.on')
              })
            : live
              ? jsx('span', {
                  style: {
                    marginLeft: 'auto',
                    fontSize: 10,
                    color: 'var(--ui-text-tertiary, #888)',
                    border: '1px solid var(--ui-border, rgba(127,127,127,.3))',
                    borderRadius: 999,
                    padding: '0 6px',
                    lineHeight: '14px'
                  },
                  children: 'live'
                })
              : null
        ]
      }),

      jsx('div', {
        style: { flex: '0 0 auto', color: 'var(--ui-text-secondary, #aaa)', lineHeight: 1.45, minHeight: 17 },
        children: action || '—'
      }),

      // Updated: one glance tells frozen page from working agent.
      jsxs('div', {
        style: {
          display: 'flex',
          alignItems: 'center',
          gap: 5,
          flex: '0 0 auto',
          fontSize: 11,
          color: 'var(--ui-text-tertiary, #888)'
        },
        children: [
          jsx(Dot, { color, pulse: false }),
          jsx('span', { children: tr(lang, 'updated', data ? hhmmss(data.updated) : '—') })
        ]
      }),

      // Preview: card-local only, never writes the state file.
      showPreview ? jsxs('div', {
        style: { flex: '0 0 auto', display: 'flex', flexDirection: 'column', gap: 4 },
        children: [
          jsx('div', {
            style: { fontSize: 10, color: 'var(--ui-text-tertiary, #888)' },
            children: tr(lang, 'preview.title')
          }),
          jsx('div', {
            style: { display: 'flex', flexWrap: 'wrap', gap: 4 },
            children: PREVIEW_STATES.map(k =>
              jsx(
                'button',
                {
                  type: 'button',
                  onClick: () => {
                    try {
                      if (typeof haptic === 'function') haptic('tap')
                    } catch (e) {}
                    setPreview(p => (p === k ? null : k))
                  },
                  style: {
                    fontSize: 11,
                    padding: '2px 8px',
                    borderRadius: 999,
                    cursor: 'pointer',
                    border: `1px solid ${(preview || liveState) === k ? COLORS[k] : 'var(--ui-border, rgba(127,127,127,.3))'}`,
                    background: 'transparent',
                    color: (preview || liveState) === k ? COLORS[k] : 'var(--ui-text-secondary, #aaa)'
                  },
                  children: tr(lang, `state.${k}`)
                },
                k
              )
            )
          })
        ]
      }) : null,

      // Task card
      showPlan ? jsxs('div', {
        style: {
          flex: '1 1 auto',
          minHeight: 90,
          display: 'flex',
          flexDirection: 'column',
          gap: 6,
          padding: 10,
          borderRadius: 10,
          border: '1px solid var(--ui-border, rgba(127,127,127,0.25))',
          background: 'var(--ui-surface-1, rgba(127,127,127,0.06))',
          overflow: 'hidden'
        },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 6, flex: '0 0 auto' },
            children: [
              jsx('span', { style: { fontWeight: 600 }, children: tr(lang, 'plan.title') }),
              allDone
                ? jsx('span', {
                    style: {
                      padding: '1px 6px',
                      borderRadius: 999,
                      fontSize: 10,
                      lineHeight: '14px',
                      color: '#3ddc84',
                      border: '1px solid #3ddc8455',
                      background: '#3ddc8414'
                    },
                    children: tr(lang, 'plan.allDone')
                  })
                : null,
              jsx('span', {
                style: { marginLeft: 'auto', color: 'var(--ui-text-tertiary, #888)', fontSize: 11 },
                children: total ? `${done}/${total}` : '—'
              })
            ]
          }),
          jsx('div', {
            style: {
              height: 3,
              borderRadius: 999,
              background: 'var(--ui-border, rgba(127,127,127,0.25))',
              overflow: 'hidden',
              flex: '0 0 auto'
            },
            children: jsx('div', {
              style: { width: `${pct}%`, height: '100%', background: allDone ? '#3ddc84' : color, transition: 'width .3s ease' }
            })
          }),
          jsx('div', {
            style: { overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 4, flex: '1 1 auto' },
            children: total
              ? tasks.map((task, i) =>
                  jsxs(
                    'div',
                    {
                      style: {
                        display: 'flex',
                        gap: 6,
                        alignItems: 'flex-start',
                        paddingLeft: task.lvl ? 12 : 0,
                        color: task.done
                          ? 'var(--ui-text-tertiary, #888)'
                          : task.s === 'in_progress'
                            ? 'var(--ui-text-primary, inherit)'
                            : 'var(--ui-text-secondary, #aaa)',
                        textDecoration: task.s === 'cancelled' ? 'line-through' : 'none'
                      },
                      children: [
                        jsx('span', {
                          style: { flex: '0 0 auto', color: task.done ? '#3ddc84' : color, lineHeight: '16px' },
                          children: mark(task)
                        }),
                        jsx('span', {
                          style: {
                            lineHeight: '16px',
                            display: '-webkit-box',
                            WebkitLineClamp: 2,
                            WebkitBoxOrient: 'vertical',
                            overflow: 'hidden'
                          },
                          children: task.t
                        })
                      ]
                    },
                    `${task.id || i}`
                  )
                )
              : jsx('div', {
                  style: { color: 'var(--ui-text-tertiary, #888)', padding: '4px 0' },
                  children: tr(lang, 'plan.empty')
                })
          })
        ]
      }) : null,

      jsx(TodoSummary, {}),

      // Context / token meter — below the task / ledger cards, gated by the
      // show switch and by the shell actually exposing focusedUsage.
      showContext ? jsx(ContextCard, { usage, lang, showStats, stats: statsForSession(stats, storedSid) }) : null,

      // Recent actions — bottom of the rail, in the same card chrome as the
      // task / ledger / context cards (a borderless block between bordered
      // cards read as a floating interruption).
      showHistory ? jsxs('div', {
        style: {
          flex: '0 0 auto',
          display: 'flex',
          flexDirection: 'column',
          gap: 3,
          padding: 10,
          borderRadius: 10,
          border: '1px solid var(--ui-border, rgba(127,127,127,0.25))',
          background: 'var(--ui-surface-1, rgba(127,127,127,0.06))'
        },
        children: [
          jsx('div', { style: { fontWeight: 600, marginBottom: 1 }, children: tr(lang, 'history.title') }),
          history.length
            ? history.map((h, i) =>
                jsxs(
                  'div',
                  {
                    style: {
                      display: 'flex',
                      gap: 6,
                      color: 'var(--ui-text-tertiary, #888)',
                      fontSize: 11,
                      lineHeight: '15px'
                    },
                    children: [
                      jsx('span', { style: { flex: '0 0 auto' }, children: hhmmss(h.at).slice(0, 5) }),
                      jsx('span', {
                        style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                        children: h.t
                      })
                    ]
                  },
                  `h${i}`
                )
              )
            : jsx('div', { style: { color: 'var(--ui-text-tertiary, #888)', fontSize: 11 }, children: tr(lang, 'history.empty') })
        ]
      }) : null,

      jsx('div', {
        style: { flex: '0 0 auto', fontSize: 10, color: 'var(--ui-text-tertiary, #888)', textAlign: 'right' },
        title: data && data.version ? `v${data.version}` : undefined,
        children: gateway === 'open' ? name : `gateway: ${gateway}`
      }),

      jsx(SetsPanel, {
        open: setsOpen,
        onClose: () => setSetsOpen(false),
        lang,
        onChanged: () => {
          if (typeof PULL === 'function') PULL()
        }
      })
    ]
  })
}

// ---------------------------------------------------------------- todos
//
// The pending-task ledger lives in `<hermes home>/memory/pending-tasks.md`.
// Reads go through GET /todos; every mutation goes through the backend, which
// calls the one shared write path (todo_ledger.py) — so the rail, the Feishu
// card and the CLI can never drift apart. No ledger is ever edited here.

const TODOS_ROUTE = '/todos'
const TODOS_POLL_MS = 10000
// Who a row is blocked on decides both the section and the chip colour — the
// ledger's own vocabulary (主人 / 我 / 上游 / 自动 / 条件), same as the chat card.
// `decided` sits last on purpose: those rows are the owner's settled calls
// (不换 / 搁置 / 放着) kept as a record — dormant, not pending. Bucketing purely by
// who a row is blocked on put them under 「等你拍板」 with live buttons, so the
// section header counted 4 while every row read 「已拍板」.
const TODO_BUCKETS = ['you', 'mine', 'external', 'auto', 'cond', 'other', 'decided']
const TODO_BUCKET_COLOR = {
  you: 'var(--ui-accent, #4a9eff)',
  mine: '#3ddc84',
  external: '#a06bff',
  auto: '#8a8a8a',
  cond: '#ffa33d',
  other: '#8a8a8a',
  decided: '#6f9f83'
}
const todoBucketColor = bucket => TODO_BUCKET_COLOR[bucket] || TODO_BUCKET_COLOR.other
// The same rule the backend applies, repeated here on purpose: a gateway that
// has not been restarted since the plugin update still buckets by 「卡在谁」 and
// would paint settled rows under 「等你拍板」. Deriving it from the row itself keeps
// the page honest with either backend version.
const TODO_DECIDED_RE = /[✅☑✔]|已拍板|已结案|已完成/
const todoBucketOf = item =>
  TODO_DECIDED_RE.test(String((item && item.state) || '')) ? 'decided' : (item && item.bucket) || 'other'
// The ledger's own vocabulary says 「我」; the UI should say who that is.
const whoLabel = (who, name) => {
  const raw = String((who && who.who) || who || '')
  return raw === '我' ? String(name || '') || raw : raw
}
const todoCounts = rows =>
  (rows || []).reduce((acc, item) => {
    const bucket = todoBucketOf(item)
    acc[bucket] = (acc[bucket] || 0) + 1
    return acc
  }, {})
// Route / sidebar-nav area names, with literals for shells that predate the
// SDK constants (a missing constant would otherwise register into `undefined`).
const ROUTES_AREA_NAME = sdk.ROUTES_AREA || 'routes'
const NAV_AREA_NAME = sdk.SIDEBAR_NAV_AREA || 'sidebar.nav'

const openTodos = () => {
  try {
    if (host && typeof host.navigate === 'function') host.navigate(TODOS_ROUTE)
  } catch (e) {}
}

const todoBtn = kind => ({
  font: 'inherit',
  fontSize: 11,
  lineHeight: '16px',
  padding: '2px 9px',
  borderRadius: 999,
  cursor: 'pointer',
  color: kind === 'primary' ? 'var(--ui-accent, #4a9eff)' : 'inherit',
  border:
    kind === 'primary'
      ? '1px solid var(--ui-accent, #4a9eff)'
      : '1px solid var(--ui-border, rgba(127,127,127,.3))',
  background: 'transparent'
})

const todoInput = extra => ({
  font: 'inherit',
  fontSize: 12,
  padding: '4px 8px',
  borderRadius: 8,
  color: 'inherit',
  border: '1px solid var(--ui-border, rgba(127,127,127,.3))',
  background: 'transparent',
  minWidth: 0,
  ...extra
})

const todoCard = {
  border: '1px solid var(--ui-border, rgba(127,127,127,.22))',
  borderRadius: 10,
  padding: '8px 10px',
  display: 'flex',
  flexDirection: 'column',
  gap: 5
}

const muted = { color: 'var(--ui-text-tertiary, #888)' }

/** Ledger snapshot: polled (cheap markdown read), never a socket dependency. */
function useTodos(interval) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const reload = () =>
    rest('/todos')
      .then(d => {
        setData(d)
        setError('')
        return d
      })
      .catch(e => {
        setError(String((e && e.message) || e || 'error'))
        return null
      })
  useEffect(() => {
    let alive = true
    const tick = () => {
      rest('/todos')
        .then(d => {
          if (!alive) return
          setData(d)
          setError('')
        })
        .catch(e => {
          if (alive) setError(String((e && e.message) || e || 'error'))
        })
    }
    tick()
    const timer = setInterval(tick, interval)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [interval])
  return [data, error, reload, setData]
}

/** Pane block: the ledger in three lines, one tap from the full list. */
function TodoSummary() {
  const railData = useValue($rail)
  const [data] = useTodos(TODOS_POLL_MS)
  const ui = (railData && railData.ui) || DEFAULT_UI
  const lang = ui.language || detectLang()
  if (ui.show && ui.show.todos === false) return null
  if (!data || data.ok === false || data.exists === false || data.available === false) return null
  const agentName = ui.name || DEFAULT_UI.name
  const s = data.summary || {}
  // Count from the rows themselves: a backend that predates this plugin build
  // still buckets by 「卡在谁」, and its summary would claim settled rows are waiting.
  const rows = Array.isArray(data.open) ? data.open : null
  const counts = rows ? todoCounts(rows) : s
  const total = rows ? rows.length : Number(s.total || 0)
  const warn = Number(s.warn || 0)
  const oldest = s.oldest
  const accent = warn ? '#ffa33d' : 'var(--ui-accent, #4a9eff)'
  return jsxs('button', {
    type: 'button',
    onClick: openTodos,
    title: tr(lang, 'todo.openPage'),
    style: {
      flex: '0 0 auto',
      textAlign: 'left',
      font: 'inherit',
      cursor: 'pointer',
      display: 'flex',
      flexDirection: 'column',
      gap: 4,
      padding: '8px 10px',
      borderRadius: 10,
      color: 'inherit',
      border: '1px solid var(--ui-border, rgba(127,127,127,0.25))',
      background: 'transparent'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 6 },
        children: [
          jsx('span', { style: { fontWeight: 600 }, children: tr(lang, 'todo.title') }),
          warn
            ? jsx('span', {
                style: {
                  fontSize: 10,
                  lineHeight: '14px',
                  padding: '0 6px',
                  borderRadius: 999,
                  color: '#ffa33d',
                  border: '1px solid #ffa33d55'
                },
                children: `⚠️ ${warn}`
              })
            : null,
          jsx('span', {
            style: { marginLeft: 'auto', fontWeight: 600, fontSize: 14, color: accent },
            children: String(total)
          })
        ]
      }),
      jsxs('div', {
        style: { display: 'flex', gap: 8, flexWrap: 'wrap', fontSize: 11, ...muted },
        children: TODO_BUCKETS.filter(bucket => Number(counts[bucket] || 0) > 0).map(bucket =>
          jsx(
            'span',
            {
              style: bucket === 'you' ? { color: 'var(--ui-text-secondary, #bbb)' } : undefined,
              children: `${tr(lang, `todo.bucket.${bucket}`, agentName)} ${Number(counts[bucket] || 0)}`
            },
            bucket
          )
        )
      }),
      oldest
        ? jsx('div', {
            style: { fontSize: 11, color: warn ? '#ffa33d' : 'var(--ui-text-tertiary, #888)' },
            children: `${tr(lang, 'todo.oldest')} ${oldest.id} · ${tr(lang, 'todo.days', Math.round(Number(oldest.days || 0)))}`
          })
        : null
    ]
  })
}

/** Full page: the whole ledger, with the actions the Feishu card already has. */
function TodoPage() {
  const railData = useValue($rail)
  const [data, error, , setData] = useTodos(8000)
  const [busy, setBusy] = useState('')
  const [flash, setFlash] = useState('')
  const [openId, setOpenId] = useState('')
  const [form, setForm] = useState(null)
  const ui = (railData && railData.ui) || DEFAULT_UI
  const lang = ui.language || detectLang()
  const agentName = ui.name || DEFAULT_UI.name

  const act = (id, action) => {
    if (!id) return
    setBusy(`${id}:${action}`)
    rest(`/todos/${id}/action`, { method: 'POST', body: { action } })
      .then(d => {
        setData(d)
        setFlash(d.message || '')
        if (action === 'detail') setOpenId(id)
        else if (action === 'done' || action === 'undo') setOpenId('')
      })
      .catch(e => setFlash(`${tr(lang, 'todo.failed')}: ${(e && e.message) || e}`))
      .then(() => setBusy(''))
  }

  const submit = () => {
    if (!form || !String(form.title || '').trim()) return
    setBusy('add')
    rest('/todos', {
      method: 'POST',
      body: { title: form.title, who: form.who || '主人', next: form.next || '' }
    })
      .then(d => {
        setData(d)
        setFlash(d.message || '')
        setForm(null)
      })
      .catch(e => setFlash(`${tr(lang, 'todo.failed')}: ${(e && e.message) || e}`))
      .then(() => setBusy(''))
  }

  const s = (data && data.summary) || {}
  const rows = data && Array.isArray(data.open) ? data.open : []
  const closed = data && Array.isArray(data.closed) ? data.closed : []
  // A profile without a ledger (or an older install that never had one) gets a
  // plain notice instead of an empty list plus a form that cannot be saved.
  const missing = Boolean(data && data.exists === false)
  // A profile with the markdown but without scripts/todo_ledger.py: show the
  // rows, disable every action, say why once at the top.
  const readOnly = Boolean(data && data.writable === false)

  const addForm = !form ? null : jsxs('div', {
    style: { ...todoCard, gap: 6 },
    children: [
      jsx('div', { style: { fontWeight: 600, fontSize: 12 }, children: tr(lang, 'todo.addTitle') }),
      jsx('input', {
        value: form.title,
        placeholder: tr(lang, 'todo.addTitle'),
        autoFocus: true,
        onChange: e => setForm({ ...form, title: e.target.value }),
        onKeyDown: e => {
          if (e.key === 'Enter') submit()
          if (e.key === 'Escape') setForm(null)
        },
        style: todoInput({ width: '100%', boxSizing: 'border-box' })
      }),
      jsxs('div', {
        style: { display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' },
        children: [
          jsx('span', { style: { fontSize: 11, ...muted }, children: tr(lang, 'todo.who') }),
          jsx('select', {
            value: form.who,
            onChange: e => setForm({ ...form, who: e.target.value }),
            style: todoInput({}),
            children: ['主人', '我', '上游', '自动', '条件'].map(w =>
              jsx('option', { value: w, children: w }, w)
            )
          }),
          jsx('input', {
            value: form.next,
            placeholder: tr(lang, 'todo.next'),
            onChange: e => setForm({ ...form, next: e.target.value }),
            style: todoInput({ flex: '1 1 160px' })
          }),
          jsx('button', {
            type: 'button',
            onClick: submit,
            disabled: busy === 'add' || !String(form.title || '').trim(),
            style: todoBtn('primary'),
            children: tr(lang, 'todo.save')
          }),
          jsx('button', {
            type: 'button',
            onClick: () => setForm(null),
            style: todoBtn(),
            children: tr(lang, 'todo.cancel')
          })
        ]
      })
    ]
  })

  const rowView = item => {
    const expanded = openId === item.id
    const bucket = todoBucketOf(item)
    const days =
      item.days === null || item.days === undefined
        ? ''
        : ` · ${tr(lang, 'todo.days', Math.round(Number(item.days)))}`
    return jsxs(
      'div',
      {
        style: todoCard,
        children: [
          jsxs('div', {
            style: { display: 'flex', gap: 8, alignItems: 'flex-start' },
            children: [
              jsx('span', {
                style: {
                  fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
                  fontSize: 11,
                  paddingTop: 2,
                  ...muted
                },
                children: item.id
              }),
              jsx('span', {
                style: {
                  flex: '0 0 auto',
                  fontSize: 10,
                  lineHeight: '15px',
                  padding: '0 7px',
                  borderRadius: 999,
                  whiteSpace: 'nowrap',
                  color: todoBucketColor(bucket),
                  border: `1px solid ${todoBucketColor(bucket)}66`,
                  background: `${todoBucketColor(bucket)}14`
                },
                children: whoLabel(item.who, agentName)
              }),
              jsx('span', {
                style: { flex: '1 1 auto', lineHeight: '18px' },
                children: item.title
              }),
              item.warn
                ? jsx('span', {
                    style: {
                      fontSize: 10,
                      lineHeight: '14px',
                      padding: '0 6px',
                      borderRadius: 999,
                      color: '#ffa33d',
                      border: '1px solid #ffa33d55',
                      whiteSpace: 'nowrap'
                    },
                    children: `⚠️ ${tr(lang, 'todo.warn')}`
                  })
                : null
            ]
          }),
          jsxs('div', {
            style: { display: 'flex', gap: 10, flexWrap: 'wrap', fontSize: 11, ...muted },
            children: [
              jsx('span', { children: item.state }),
              jsx('span', { children: `${tr(lang, 'todo.raised')} ${item.raised}${days}` }),
              jsx('span', { children: `${tr(lang, 'todo.checked')} ${item.checked}` })
            ]
          }),
          expanded
            ? jsx('div', {
                style: {
                  fontSize: 11.5,
                  lineHeight: '17px',
                  color: 'var(--ui-text-secondary, #bbb)',
                  borderTop: '1px solid var(--ui-border, rgba(127,127,127,.2))',
                  paddingTop: 5
                },
                children: `${tr(lang, 'todo.next')}：${item.next}`
              })
            : null,
          jsxs('div', {
            style: { display: 'flex', gap: 6, flexWrap: 'wrap' },
            children: (bucket === 'decided'
              ? // Settled rows get no 完成/推迟: the owner already ruled, so the only
                // thing left is filing it away (结案) or reading the default action.
                [
                  jsx('button', {
                    type: 'button',
                    onClick: () => act(item.id, 'done'),
                    disabled: readOnly || busy === `${item.id}:done`,
                    style: todoBtn(),
                    children: tr(lang, 'todo.archive')
                  })
                ]
              : [
                  jsx('button', {
                    type: 'button',
                    onClick: () => act(item.id, 'done'),
                    disabled: readOnly || busy === `${item.id}:done`,
                    style: todoBtn('primary'),
                    children: tr(lang, 'todo.done')
                  }),
                  jsx('button', {
                    type: 'button',
                    onClick: () => act(item.id, 'postpone'),
                    disabled: readOnly || busy === `${item.id}:postpone`,
                    style: todoBtn(),
                    children: tr(lang, 'todo.postpone')
                  })
                ]
            ).concat([
              jsx('button', {
                type: 'button',
                onClick: () => setOpenId(expanded ? '' : item.id),
                style: todoBtn(),
                children: tr(lang, 'todo.detail')
              })
            ])
          })
        ]
      },
      item.id
    )
  }

  const closedSection = jsxs('div', {
    style: { display: 'flex', flexDirection: 'column', gap: 4, marginTop: 4 },
    children: [
      jsx('div', {
        style: { fontWeight: 600, fontSize: 12, ...muted },
        children: tr(lang, 'todo.closed')
      })
    ].concat(
      closed.map(entry =>
        jsxs(
          'div',
          {
            style: { display: 'flex', gap: 8, alignItems: 'center', fontSize: 11.5, ...muted },
            children: [
              jsx('span', { style: { flex: '0 0 auto' }, children: entry.date }),
              jsx('span', { style: { flex: '1 1 auto' }, children: `${entry.id} ${entry.title}` }),
              jsx('button', {
                type: 'button',
                onClick: () => act(entry.id, 'undo'),
                disabled: readOnly || busy === `${entry.id}:undo`,
                style: todoBtn(),
                children: tr(lang, 'todo.undo')
              })
            ]
          },
          `closed-${entry.id}`
        )
      )
    )
  })

  return jsxs('div', {
    style: {
      padding: '18px 22px',
      boxSizing: 'border-box',
      height: '100%',
      overflowY: 'auto',
      display: 'flex',
      flexDirection: 'column',
      gap: 10,
      color: 'var(--ui-text-primary, inherit)',
      fontSize: 13
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap' },
        children: [
          jsx('div', { style: { fontWeight: 600, fontSize: 15 }, children: tr(lang, 'todo.pageTitle') }),
          jsx('span', { style: { fontSize: 11.5, ...muted }, children: String(Number(s.total || 0)) }),
          data && data.updated
            ? jsx('span', {
                style: { fontSize: 11, ...muted },
                children: tr(lang, 'todo.updated', hhmmss(data.updated).slice(0, 5))
              })
            : null,
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'flex', gap: 6 },
            children: missing || readOnly
              ? []
              : [
                  jsx('button', {
                    type: 'button',
                    onClick: () => setForm(form ? null : { title: '', who: '主人', next: '' }),
                    style: todoBtn('primary'),
                    children: tr(lang, 'todo.new')
                  })
                ]
          })
        ]
      }),
      error
        ? jsx('div', {
            style: { fontSize: 11.5, color: '#ffa33d' },
            children: `${tr(lang, 'todo.failed')}: ${error}`
          })
        : null,
      readOnly
        ? jsx('div', { style: { fontSize: 11.5, color: '#ffa33d' }, children: tr(lang, 'todo.readOnly') })
        : null,
      flash ? jsx('div', { style: { fontSize: 11.5, color: '#3ddc84' }, children: flash }) : null,
      form ? addForm : null,
      missing
        ? jsx('div', { style: { fontSize: 12, ...muted }, children: tr(lang, 'todo.none') })
        : rows.length
          ? jsxs('div', {
              style: { display: 'flex', flexDirection: 'column', gap: 10 },
              children: TODO_BUCKETS.map(bucket => {
                const items = rows.filter(item => todoBucketOf(item) === bucket)
                if (!items.length) return null
                const color = todoBucketColor(bucket)
                return jsxs(
                  'div',
                  {
                    style: { display: 'flex', flexDirection: 'column', gap: 6 },
                    children: [
                      jsxs('div', {
                        style: { display: 'flex', alignItems: 'center', gap: 6 },
                        children: [
                          jsx('span', {
                            style: {
                              width: 7,
                              height: 7,
                              borderRadius: 999,
                              flex: '0 0 auto',
                              background: color
                            }
                          }),
                          jsx('span', {
                            style: { fontWeight: 600, fontSize: 12, color },
                            children: tr(lang, `todo.bucket.${bucket}`, agentName)
                          }),
                          jsx('span', {
                            style: { fontSize: 11, ...muted },
                            children: String(items.length)
                          })
                        ]
                      })
                    ].concat(items.map(rowView))
                  },
                  bucket
                )
              })
            })
          : jsx('div', { style: { fontSize: 12, ...muted }, children: tr(lang, 'todo.allDone') }),
      closed.length ? closedSection : null
    ]
  })
}

// Status-bar chip: shows busy/idle without stealing a pane slot.
function EmmaChip() {
  const data = useValue($rail)
  const [, setTick] = useState(0)
  useEffect(() => {
    const timer = setInterval(() => setTick(x => x + 1), 2000)
    return () => clearInterval(timer)
  }, [])
  const state = data ? effectiveState(data, Date.now()) : 'idle'
  const ui = (data && data.ui) || DEFAULT_UI
  const lang = ui.language || detectLang()
  const color = COLORS[state] || COLORS.idle
  const busy = state === 'thinking' || state === 'working' || state === 'creating'
  const name = ui.name || DEFAULT_UI.name
  const action = (data && data.task) || ''
  const label = tr(lang, `state.${state}`)

  return jsx('div', {
    title: `${name} · ${label}${action ? ` · ${action}` : ''}`,
    style: {
      display: 'inline-flex',
      alignItems: 'center',
      gap: 5,
      padding: '0 4px',
      color: 'var(--ui-text-secondary, #aaa)',
      fontSize: 11,
      cursor: 'default',
      userSelect: 'none'
    },
    children: [
      jsx('style', {
        children: '@keyframes railPulse{0%,100%{opacity:1}50%{opacity:.35}}'
      }),
      jsx(Dot, { color, pulse: busy }),
      jsx('span', { children: label })
    ]
  })
}

const withTimeout = (promise, ms) =>
  Promise.race([promise, new Promise(resolve => setTimeout(() => resolve(null), ms))])

// Helpers and components exported for the offline test suite (the runtime host
// only reads `export default`; named exports are harmless there).
export { extraSlotCount, lookSetBadge, lookMediaFor, PREVIEW_STATES, SetsPanel, statsForSession }

export default {
  id: PLUGIN_ID,
  name: 'Hermes Status Rail',
  async register(ctx) {
    let disposed = false
    let cleanup = null
    // Local cache helpers: ctx.storage is absent on older shells.
    const cacheName = value => {
      try {
        ctx.storage.set('display_name', value)
      } catch (e) {}
    }
    const cachedName = (() => {
      try {
        return ctx.storage.get('display_name', '')
      } catch (e) {
        return ''
      }
    })()

    // The redesign (portal) shell keeps ONE consolidated right-hand side
    // panel: Overview pinned first, Files/Review/Terminal and plugin panes as
    // its tabs. Below the wide breakpoint that panel is a sheet whose tab strip
    // only lists the zone's collapsible panes — so a rail docked into its own
    // column (the classic right sidebar) never shows on a phone. Dock into the
    // Overview zone there, and keep the classic right sidebar otherwise.
    const inPortalShell = () => {
      try {
        return document.documentElement.dataset.shell === 'portal'
      } catch (e) {
        return false
      }
    }

    // Pane tab shows the configured display name. The cached name paints right
    // on the first frame; /state (or /config, where it exists) then refreshes it.
    // The pane's chrome follows the shell too: the redesign (portal) shell docks
    // it into the consolidated right-hand side panel and makes it collapsible;
    // the classic shell keeps the classic right sidebar and stays
    // non-collapsible (a classic compact window would hide it with no way back).
    let paneTitle = ''
    let lastPortal = null
    let observer = null
    let stopPoll = null
    let stopEvent = null
    // Warn once per failure streak (a host that keeps rejecting the pane would
    // otherwise get one console.warn per 2s poll).
    let paneWarned = false
    // A second register() on the same module instance replaces the first:
    // stop the old watcher and mark the old closure disposed before setting up.
    if (activeDispose) {
      try {
        activeDispose()
      } catch (e) {}
      activeDispose = null
    }
    const stop = () => {
      if (disposed) return
      disposed = true
      if (observer) {
        try {
          observer.disconnect()
        } catch (e) {}
        if (shellObserver === observer) shellObserver = null
      }
      if (typeof stopPoll === 'function') {
        try {
          stopPoll()
        } catch (e) {}
      }
      stopPoll = null
      if (typeof stopEvent === 'function') {
        try {
          stopEvent()
        } catch (e) {}
      }
      stopEvent = null
    }
    cleanup = () => {
      stop()
      if (activeDispose === cleanup) activeDispose = null
    }
    activeDispose = cleanup
    if (typeof ctx.onDispose === 'function') ctx.onDispose(cleanup)

    const syncPane = raw => {
      if (disposed) return
      const name = String(raw || '').trim()
      const next = name || paneTitle
      const portal = inPortalShell()
      if (!next || (next === paneTitle && portal === lastPortal)) {
        // Back on the chrome that last registered cleanly: the failure streak
        // is over even though no new register ran.
        if (next) paneWarned = false
        return
      }
      // Same-id re-register replaces in place — the supported refresh path.
      try {
        ctx.register({
          id: 'pane',
          area: 'panes',
          title: next,
          // width + clamps, like the core sidebars declare: the rail is a narrow
          // column by design, so a wide pane (a shared side panel, or a stored
          // sash width) must not stretch it across half the window.
          data: {
            placement: 'right',
            // Portal only: below the wide breakpoint the side panel is a sheet
            // whose tab strip lists just the zone's collapsible panes — without
            // this flag the rail is unreachable on a phone. Classic keeps the
            // classic placement (stays in the grid, not collapsible).
            collapsible: portal,
            // Portal: stack into the Overview panel zone (enforce re-homes a
            // layout that parked the rail in its own column). Classic: the
            // classic right sidebar, docked beside the workspace.
            dock: portal
              ? { pane: 'portal-overview', pos: 'center', enforce: true }
              : { pane: 'workspace', pos: 'right' },
            // Standing chrome tab, not a closable one, in both shells: a
            // hide-only tab keeps its Show/Hide row in the zone menu and stays
            // out of every close verb ("Close others / to the right"), which
            // would otherwise disable this single-pane plugin. Classic can hide
            // the tab too, just not close it. Never `uncloseable` — that flag
            // marks the chat workspace anchor and would hijack collapse/close
            // handoff.
            hideOnly: true,
            width: '280px',
            minWidth: '220px',
            maxWidth: '360px',
            // Tab-strip lead icon (the rail's own glyph), not a close button —
            // the tab is hide-only, so the strip never draws a hover ✕ on it.
            tabLead: () => jsx(RailIcon, {})
          },
          render: () => jsx(EmmaRail, {})
        })
      } catch (e) {
        // Commit nothing: the next /state poll or shell mutation retries, so a
        // failed register never leaves the pane stuck on stale chrome.
        // Defensive: the current host register() only stores the contribution,
        // but it runs registry listeners synchronously and a future host may
        // validate the dock target, so a throw must not brick the plugin.
        if (!paneWarned) {
          paneWarned = true
          try {
            if (typeof console !== 'undefined' && console.warn) {
              console.warn('[hermes-status-rail] pane register failed', e)
            }
          } catch (_) {}
        }
        return
      }
      paneWarned = false
      if (next !== paneTitle) {
        paneTitle = next
        cacheName(next)
      }
      lastPortal = portal
    }
    const setTitle = raw => syncPane(raw)
    const fallbackTitle = (typeof cachedName === 'string' && cachedName.trim()) || tr(detectLang(), 'pane.title')
    // Install the watcher before the first sync so a data-shell change that
    // lands between register() and the first setTitle is still observed.
    if (typeof MutationObserver !== 'undefined' && typeof document !== 'undefined' && document.documentElement) {
      if (shellObserver) {
        try {
          shellObserver.disconnect()
        } catch (e) {}
        shellObserver = null
      }
      try {
        observer = new MutationObserver(() => {
          if (!disposed && shellObserver === observer) syncPane(paneTitle || fallbackTitle)
        })
        observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-shell'] })
        shellObserver = observer
      } catch (e) {
        observer = null
      }
    }
    setTitle(fallbackTitle)

    ctx.register({
      id: 'chip',
      area: 'statusBar.right',
      order: 90,
      render: () => jsx(EmmaChip, {})
    })

    // The pending-task ledger is a profile-local integration point: it only
    // exists where the profile ships its own write path (scripts/todo_ledger.py).
    // Everywhere else nothing registers — no page, no sidebar row, no empty
    // screen — so the plugin looks exactly like it did before the feature.
    let todosOn = false
    try {
      const probe = await withTimeout(Promise.resolve(ctx.rest('/todos')), 2000)
      if (disposed) return cleanup
      // `available` only exists from 0.6.0 on. An older backend (plugin updated
      // but the gateway not restarted yet) must keep the page it already had,
      // otherwise the entry vanishes on reload and only comes back on restart.
      todosOn = Boolean(probe) && probe.available !== false
    } catch (e) {}
    // A rejected /todos probe also lands here; without this check a dispose
    // that happened while the probe was in flight would leave the poll below
    // running forever (stop() has already run and will not run again).
    if (disposed) return cleanup
    if (todosOn) {
      ctx.register({
        id: 'todos-page',
        area: ROUTES_AREA_NAME,
        data: { path: TODOS_ROUTE },
        render: () => jsx(TodoPage, {})
      })
      ctx.register({
        id: 'todos-nav',
        area: NAV_AREA_NAME,
        data: {
          path: TODOS_ROUTE,
          label: tr(detectLang(), 'todo.title'),
          codicon: 'checklist'
        }
      })
    }

    // One data source: poll fallback + instant broadcast, shared by rail and chip.
    // /diag is only sent from the /state poll: the broadcast payload has no
    // `version`, so reporting from both paths made the shape alternate and
    // posted on nearly every event.
    const apply = (next, opts) => {
      if (disposed) return
      if (!next || typeof next !== 'object') return
      $rail.set(next)
      // Always retry with the current name (a blank name keeps the last one):
      // a pane register that failed on a previous frame gets another chance.
      setTitle((next.ui && next.ui.name) || paneTitle || fallbackTitle)
      if (opts && opts.diag) maybeDiag(ctx, next)
    }
    const pull = () => {
      if (disposed) return
      Promise.resolve(ctx.rest('/state'))
        .then(data => apply(data, { diag: true }))
        .catch(() => {})
    }
    // Expose the plugin's own REST door + refresh to the module-level component
    // tree (the looks panel needs both; ctx is only in scope here).
    REST = ctx.rest
    PULL = pull
    pull()
    stopPoll = ctx.setInterval(pull, 2000)
    stopEvent = ctx.onEvent('plugin.hermes-status-rail.state', ev => apply(ev && (ev.payload || ev)))

    try {
      const cfg = await withTimeout(Promise.resolve(ctx.rest('/config')), 2000)
      if (disposed) return cleanup
      if (cfg && cfg.ui) setTitle(cfg.ui.name)
    } catch (e) {}
    return cleanup
  }
}
