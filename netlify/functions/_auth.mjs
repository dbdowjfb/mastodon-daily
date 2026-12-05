// Session helpers for the single-account site.
//
// There is exactly one user, so "auth" is: a shared password (env SITE_PASSWORD)
// exchanged for an HMAC-signed, HttpOnly cookie. No OAuth, no user database,
// no third-party login — nothing that needs a manual authorization flow.

import crypto from "node:crypto"

const COOKIE = "md_session"
const MAX_AGE = 30 * 24 * 60 * 60 // 30 days

export function sign(payload) {
  const body = Buffer.from(JSON.stringify(payload)).toString("base64url")
  const mac = crypto.createHmac("sha256", secret()).update(body).digest("base64url")
  return `${body}.${mac}`
}

export function verify(token) {
  if (!token || !token.includes(".")) return null
  const [body, mac] = token.split(".")
  const want = crypto.createHmac("sha256", secret()).update(body).digest("base64url")
  const a = Buffer.from(mac)
  const b = Buffer.from(want)
  if (a.length !== b.length || !crypto.timingSafeEqual(a, b)) return null
  try {
    const payload = JSON.parse(Buffer.from(body, "base64url").toString())
    if (!payload.exp || payload.exp < Math.floor(Date.now() / 1000)) return null
    return payload
  } catch {
    return null
  }
}

export function session(req) {
  const raw = req.headers.get("cookie") || ""
  const m = raw.match(new RegExp(`(?:^|;\\s*)${COOKIE}=([^;]+)`))
  return m ? verify(decodeURIComponent(m[1])) : null
}

export function requireSession(req) {
  return session(req)
}

export function sessionCookie(token, maxAge = MAX_AGE) {
  return `${COOKIE}=${encodeURIComponent(token)}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${maxAge}`
}

export function newSession() {
  return sign({ exp: Math.floor(Date.now() / 1000) + MAX_AGE })
}

export const clearedCookie = `${COOKIE}=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0`

export function json(body, status = 200, headers = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store", ...headers },
  })
}

export function ghHeaders() {
  return {
    authorization: `Bearer ${process.env.GITHUB_TOKEN}`,
    accept: "application/vnd.github+json",
    "x-github-api-version": "2022-11-28",
    "user-agent": "mastodon-daily-site",
  }
}

export function ghRepo() {
  return process.env.GH_REPO || "dbdowjfb/mastodon-daily"
}

function secret() {
  const s = process.env.SESSION_SECRET
  if (!s) throw new Error("SESSION_SECRET is not set")
  return s
}
