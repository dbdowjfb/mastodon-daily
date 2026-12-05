// Auth helpers for the single-account site.
//
// Login is Mastodon OAuth (authorization code): the user approves the app on
// their own instance and we keep the resulting access token **encrypted inside
// the session cookie** (AES-256-GCM). There is no database and no server-side
// session store, and no second account system.

import crypto from "node:crypto"

const SESSION_COOKIE = "md_session"
const STATE_COOKIE = "md_state"
const MAX_AGE = 30 * 24 * 60 * 60

export function mastodonBase() {
  return (process.env.MASTODON_BASE_URL || "https://mas.to").replace(/\/+$/, "")
}

export function siteUrl() {
  return (process.env.SITE_URL || "https://mstdndaily.netlify.app").replace(/\/+$/, "")
}

export function redirectUri() {
  return `${siteUrl()}/api/auth/callback`
}

// ---------------------------------------------------------------- HMAC (state)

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

// ---------------------------------------------------------------- AES (session)

function key() {
  return crypto.createHash("sha256").update(secret()).digest()
}

export function seal(obj) {
  const iv = crypto.randomBytes(12)
  const cipher = crypto.createCipheriv("aes-256-gcm", key(), iv)
  const enc = Buffer.concat([cipher.update(JSON.stringify(obj), "utf8"), cipher.final()])
  return Buffer.concat([iv, cipher.getAuthTag(), enc]).toString("base64url")
}

export function unseal(raw) {
  try {
    const buf = Buffer.from(raw, "base64url")
    const iv = buf.subarray(0, 12)
    const tag = buf.subarray(12, 28)
    const enc = buf.subarray(28)
    const decipher = crypto.createDecipheriv("aes-256-gcm", key(), iv)
    decipher.setAuthTag(tag)
    const plain = Buffer.concat([decipher.update(enc), decipher.final()]).toString()
    return JSON.parse(plain)
  } catch {
    return null
  }
}

// ---------------------------------------------------------------- cookies

function cookieValue(req, name) {
  const raw = req.headers.get("cookie") || ""
  const m = raw.match(new RegExp(`(?:^|;\\s*)${name}=([^;]+)`))
  return m ? decodeURIComponent(m[1]) : null
}

export function session(req) {
  const raw = cookieValue(req, SESSION_COOKIE)
  if (!raw) return null
  const payload = unseal(raw)
  if (!payload || !payload.exp || payload.exp < Math.floor(Date.now() / 1000)) return null
  return payload
}

export function requireSession(req) {
  return session(req)
}

export function tokenOf(req) {
  const s = session(req)
  return s && s.token ? s.token : null
}

export function newSession(acct, token) {
  return seal({ acct, token, exp: Math.floor(Date.now() / 1000) + MAX_AGE })
}

export function sessionCookie(value, maxAge = MAX_AGE) {
  return `${SESSION_COOKIE}=${encodeURIComponent(value)}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${maxAge}`
}

export function stateCookie(state) {
  return `${STATE_COOKIE}=${encodeURIComponent(sign({ state, exp: Math.floor(Date.now() / 1000) + 600 }))}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=600`
}

export function readState(req) {
  return verify(cookieValue(req, STATE_COOKIE))
}

export const clearedCookie = `${SESSION_COOKIE}=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0`
export const clearedState = `${STATE_COOKIE}=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0`

// ---------------------------------------------------------------- misc

export function json(body, status = 200, headers = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store", ...headers },
  })
}

export function redirect(location, headers = {}) {
  return new Response(null, { status: 302, headers: { location, "cache-control": "no-store", ...headers } })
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
