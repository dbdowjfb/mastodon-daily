// POST /api/login {password} -> sets the signed session cookie.
import crypto from "node:crypto"

import { json, newSession, sessionCookie } from "./_auth.mjs"

export default async (req) => {
  if (req.method !== "POST") return json({ error: "method not allowed" }, 405)

  const expected = process.env.SITE_PASSWORD
  if (!expected) return json({ error: "SITE_PASSWORD is not configured" }, 500)

  let body = {}
  try {
    body = await req.json()
  } catch {
    return json({ error: "bad json" }, 400)
  }

  const given = String(body.password || "")
  const a = Buffer.from(given)
  const b = Buffer.from(expected)
  const ok = a.length === b.length && crypto.timingSafeEqual(a, b)
  if (!ok) return json({ error: "wrong password" }, 401)

  return json({ ok: true }, 200, { "set-cookie": sessionCookie(newSession()) })
}
