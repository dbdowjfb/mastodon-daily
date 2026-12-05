// GET /api/feed-data -> profile + candidate posts for the in-browser ranker.
//
// The browser has no Mastodon token (and must not get one), so this function
// proxies the few reads we need with the OAuth token sealed in the session
// cookie. Ranking itself happens in the browser (public/local-refresh.js) with
// a small cached embedding model: no GitHub run, no publish.
import { json, mastodonBase, requireSession, tokenOf } from "./_auth.mjs"

const PROFILE_LIMIT = 40
const MAX_CANDIDATES = 60
const WINDOW_HOURS = 48

const ENTITIES = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'" }

export function stripHtml(s) {
  return String(s || "")
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/<\/p>/gi, "\n")
    .replace(/<[^>]+>/g, "")
    .replace(/&(amp|lt|gt|quot|#39);/g, (m) => ENTITIES[m] || m)
    .trim()
}

export function normalize(status, source) {
  const st = status.reblog || status
  const acct = st.account || {}
  const media = (st.media_attachments || [])
    .map((m) => m.preview_url || m.url)
    .filter(Boolean)
  return {
    id: st.id,
    url: st.url || st.uri,
    created_at: st.created_at,
    author: acct.acct,
    author_name: acct.display_name,
    text: stripHtml(st.content),
    tags: (st.tags || []).map((t) => t.name),
    language: st.language || null,
    media,
    source,
    favourites: st.favourites_count || 0,
    reblogs: st.reblogs_count || 0,
  }
}

function dedupe(list) {
  const seen = new Set()
  const out = []
  for (const it of list) {
    if (!it.id || seen.has(it.id)) continue
    seen.add(it.id)
    out.push(it)
  }
  return out
}

export default async (req) => {
  if (req.method !== "GET") return json({ error: "method not allowed" }, 405)
  if (!requireSession(req)) return json({ error: "unauthorized" }, 401)

  const token = tokenOf(req)
  if (!token) return json({ error: "no Mastodon token in session", hint: "log in again" }, 401)

  const get = async (path) => {
    const res = await fetch(`${mastodonBase()}${path}`, {
      headers: { authorization: `Bearer ${token}` },
    })
    if (!res.ok) throw new Error(`${path} -> ${res.status}`)
    return res.json()
  }

  try {
    const me = await get("/api/v1/accounts/verify_credentials")
    const [favs, marks, boosts, home, local] = await Promise.all([
      get(`/api/v1/favourites?limit=${PROFILE_LIMIT}`),
      get(`/api/v1/bookmarks?limit=${PROFILE_LIMIT}`),
      get(`/api/v1/accounts/${me.id}/statuses?limit=${PROFILE_LIMIT}&exclude_replies=true`),
      get("/api/v1/timelines/home?limit=40"),
      get("/api/v1/timelines/public?local=true&limit=20"),
    ])

    const signals = dedupe([
      ...favs.map((s) => normalize(s, "fav")),
      ...marks.map((s) => normalize(s, "bookmark")),
      ...boosts
        .filter((s) => s.reblog)
        .map((s) => normalize(s, "boost")),
    ])
    signals.sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))

    const engaged = new Set(signals.map((s) => s.id))
    const cutoff = Date.now() - WINDOW_HOURS * 3600 * 1000
    const candidates = dedupe([
      ...home.map((s) => normalize(s, "home")),
      ...local.map((s) => normalize(s, "local")),
    ])
      .filter((it) => !engaged.has(it.id))
      .filter((it) => it.text || it.media.length)
      .filter((it) => {
        const t = Date.parse(it.created_at)
        return Number.isNaN(t) || t >= cutoff
      })
      .slice(0, MAX_CANDIDATES)

    return json({
      instance: mastodonBase(),
      profile: signals.slice(0, PROFILE_LIMIT),
      candidates,
      fetchedAt: new Date().toISOString(),
    })
  } catch (e) {
    return json({ error: "mastodon fetch failed", detail: String(e).slice(0, 160) }, 502)
  }
}
