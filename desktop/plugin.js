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

// One snapshot shared by the rail and the status-bar chip: polled once.
const $rail = atom(null)

const COLORS = {
  idle: '#4a9eff',
  thinking: '#a06bff',
  working: '#ffa33d',
  creating: '#35d0c0',
  milestone: '#ffd24a',
  done: '#3ddc84',
  error: '#ff5d5d'
}

const PREVIEW_STATES = ['idle', 'thinking', 'working', 'creating', 'milestone']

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
    'sets.hint': 'One look = five clips (idle / thinking / working / creating / milestone). The cover is the clip’s first frame — tap a thumbnail to change one.',
    'sets.needBackend': 'Backend unavailable — update the plugin.'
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
    'sets.hint': '一套 = 五个状态视频。封面自动取视频首帧，点缩略图可以手动换。',
    'sets.needBackend': '后端没就绪，先更新插件。'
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

/** Code-drawn avatar: works with zero media files, follows the theme. */
function BuiltinAvatar({ color, name, busy }) {
  const initial = Array.from(String(name || 'H').trim())[0] || 'H'
  return jsxs('div', {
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
      jsx('div', {
        style: {
          position: 'absolute',
          inset: '-40%',
          background: `conic-gradient(from 0deg, transparent 0deg, ${color}77 90deg, transparent 180deg)`,
          opacity: 0.55,
          animation: busy ? 'railSpin 3.6s linear infinite' : 'none'
        }
      }),
      jsx('span', {
        style: {
          position: 'relative',
          fontSize: 34,
          fontWeight: 700,
          letterSpacing: 1,
          color,
          textShadow: `0 0 22px ${color}aa`,
          animation: busy ? 'railPulse 2s ease-in-out infinite' : 'none'
        },
        children: initial
      })
    ]
  })
}

/** media avatar with a fallback chain: video → poster → builtin. */
function Avatar({ ui, state, color, name, busy, media: mediaOverride }) {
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
    return jsx(BuiltinAvatar, { color, name, busy })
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

  return jsx(BuiltinAvatar, { color, name, busy })
}

/* ── 形象套（Looks）──────────────────────────────────────────────────────
   一套 = 一个形象/服饰的 5 个状态视频。面板从侧栏打开，用右侧抽屉铺开，
   不受 280px 栏宽限制。所有改动都走 ctx.rest，改完重拉清单 + 让侧栏重拉
   /state，头像立刻跟着换。 */
const STATE5 = ['idle', 'thinking', 'working', 'creating', 'milestone']

function SetsPanel({ open, onClose, lang, onChanged }) {
  const [info, setInfo] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState('')
  const [renaming, setRenaming] = useState('')
  const [draft, setDraft] = useState('')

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
      .then(() => setBusy(''))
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
                    children: set.id === activeId ? tr(lang, 'sets.active') : `${set.complete ? '5/5' : ''}`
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
                    jsx('div', { children: STATE5.map(s => stateRow(active, s)) })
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
  const sid = focused || ''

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

  const plan = data ? planFor(data, sid) : { tasks: [], at: '', own: true }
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
  // ui.media" (the legacy media_dir/media_map path). done/error borrow idle.
  const mediaFor = st => {
    const activeId = looks && looks.active
    const set = activeId && Array.isArray(looks.sets) ? looks.sets.find(s => s.id === activeId) : null
    if (!set) return null
    const key = PREVIEW_STATES.includes(st) ? st : 'idle'
    const entry = (set.states && set.states[key]) || {}
    return {
      video: entry.video ? `/api/plugins/hermes-status-rail/media/${set.id}/${key}?kind=video` : null,
      poster: entry.poster ? `/api/plugins/hermes-status-rail/media/${set.id}/${key}?kind=poster` : null
    }
  }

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
          '@keyframes railSpin{to{transform:rotate(360deg)}}'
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
        children: jsx(Avatar, { ui, state, color, name, busy, media: mediaFor(state) })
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
      jsxs('div', {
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
      }),

      // Task card
      jsxs('div', {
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
      }),

      // Recent actions
      jsxs('div', {
        style: { flex: '0 0 auto', display: 'flex', flexDirection: 'column', gap: 3 },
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
      }),

      jsx('div', {
        style: { flex: '0 0 auto', fontSize: 10, color: 'var(--ui-text-tertiary, #888)', textAlign: 'right' },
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

export default {
  id: PLUGIN_ID,
  name: 'Hermes Status Rail',
  async register(ctx) {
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

    // Pane tab shows the configured display name. The cached name paints right
    // on the first frame; /state (or /config, where it exists) then refreshes it.
    let paneTitle = ''
    const setTitle = raw => {
      const next = String(raw || '').trim()
      if (!next || next === paneTitle) return
      paneTitle = next
      cacheName(next)
      // Same-id re-register replaces in place — the supported title refresh.
      ctx.register({
        id: 'pane',
        area: 'panes',
        title: next,
        // width + clamps, like the core sidebars declare: the rail is a narrow
        // column by design, so a wide pane (a shared side panel, or a stored
        // sash width) must not stretch it across half the window.
        data: {
          placement: 'right',
          dock: { pane: 'workspace', pos: 'right' },
          width: '280px',
          minWidth: '220px',
          maxWidth: '360px',
          // The side panel's hover ✕ swaps over this icon; without it the ✕
          // covers the label and closing the rail is one stray click away.
          tabLead: () => jsx(RailIcon, {})
        },
        render: () => jsx(EmmaRail, {})
      })
    }
    setTitle((typeof cachedName === 'string' && cachedName.trim()) || tr(detectLang(), 'pane.title'))

    ctx.register({
      id: 'chip',
      area: 'statusBar.right',
      order: 90,
      render: () => jsx(EmmaChip, {})
    })

    // One data source: poll fallback + instant broadcast, shared by rail and chip.
    const apply = next => {
      if (!next || typeof next !== 'object') return
      $rail.set(next)
      if (next.ui && next.ui.name) setTitle(next.ui.name)
    }
    const pull = () => {
      Promise.resolve(ctx.rest('/state'))
        .then(apply)
        .catch(() => {})
    }
    // Expose the plugin's own REST door + refresh to the module-level component
    // tree (the looks panel needs both; ctx is only in scope here).
    REST = ctx.rest
    PULL = pull
    pull()
    ctx.setInterval(pull, 2000)
    ctx.onEvent('plugin.hermes-status-rail.state', ev => apply(ev && (ev.payload || ev)))

    try {
      const cfg = await withTimeout(Promise.resolve(ctx.rest('/config')), 2000)
      if (cfg && cfg.ui) setTitle(cfg.ui.name)
    } catch (e) {}
  }
}
