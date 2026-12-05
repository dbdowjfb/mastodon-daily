// POST /api/logout -> clears the session cookie.
import { clearedCookie, json } from "./_auth.mjs"

export default async (req) => {
  if (req.method !== "POST") return json({ error: "method not allowed" }, 405)
  return json({ ok: true }, 200, { "set-cookie": clearedCookie })
}
