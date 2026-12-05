// POST /api/favourite {id} -> favourite that status **as the logged-in user**
// (the OAuth token lives encrypted in the session cookie).
import { json, mastodonBase, requireSession, tokenOf } from "./_auth.mjs"

export default async (req) => {
  if (req.method !== "POST") return json({ error: "method not allowed" }, 405)
  if (!requireSession(req)) return json({ error: "unauthorized" }, 401)

  let body = {}
  try {
    body = await req.json()
  } catch {
    return json({ error: "bad json" }, 400)
  }

  const id = String(body.id || "")
  if (!/^\d{1,32}$/.test(id)) return json({ error: "bad status id" }, 400)

  const token = tokenOf(req)
  if (!token) return json({ error: "no Mastodon token in session", hint: "log in again" }, 401)

  const res = await fetch(`${mastodonBase()}/api/v1/statuses/${id}/favourite`, {
    method: "POST",
    headers: { authorization: `Bearer ${token}` },
  })
  if (res.status === 401 || res.status === 403) {
    return json(
      { error: "token lacks write:favourites", hint: "log out and log in again to re-consent" },
      403,
    )
  }
  if (!res.ok) {
    const detail = await res.text().catch(() => "")
    return json({ error: "mastodon error", status: res.status, detail: detail.slice(0, 200) }, 502)
  }

  const data = await res.json().catch(() => ({}))
  return json({ ok: true, favourites: data.favourites_count ?? null, favourited: data.favourited ?? true })
}
