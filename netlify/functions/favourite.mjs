// POST /api/favourite {id} -> favourite that status with the site's Mastodon token.
//
// Uses the existing MASTODON_TOKEN (site env). The token needs `write:favourites`;
// if it is read-only Mastodon answers 401/403 and we surface a clear message
// instead of pretending it worked.
import { json, requireSession } from "./_auth.mjs"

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

  const base = (process.env.MASTODON_BASE_URL || "https://mas.to").replace(/\/+$/, "")
  const token = process.env.MASTODON_TOKEN
  if (!token) return json({ error: "MASTODON_TOKEN is not configured" }, 500)

  const res = await fetch(`${base}/api/v1/statuses/${id}/favourite`, {
    method: "POST",
    headers: { authorization: `Bearer ${token}` },
  })
  if (res.status === 401 || res.status === 403) {
    return json(
      {
        error: "token lacks write:favourites",
        hint: "generate a token with read + write:favourites and update MASTODON_TOKEN",
      },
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
