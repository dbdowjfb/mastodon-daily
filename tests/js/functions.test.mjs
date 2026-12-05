// Offline tests for the Netlify functions (no network, no Netlify runtime).
// run: node --test tests/js
import assert from "node:assert/strict"
import test from "node:test"

process.env.SESSION_SECRET = "test-secret"
process.env.SITE_PASSWORD = "hunter2"
process.env.GITHUB_TOKEN = "gh-token"
process.env.GH_REPO = "owner/repo"
process.env.MASTODON_BASE_URL = "https://mas.to"
process.env.MASTODON_TOKEN = "masto-token"

const auth = await import("../../netlify/functions/_auth.mjs")
const login = (await import("../../netlify/functions/login.mjs")).default
const logout = (await import("../../netlify/functions/logout.mjs")).default
const refresh = (await import("../../netlify/functions/refresh.mjs")).default
const favourite = (await import("../../netlify/functions/favourite.mjs")).default

const req = (path, { method = "GET", body, cookie, headers = {} } = {}) =>
  new Request(`http://localhost/api/${path}`, {
    method,
    headers: { "content-type": "application/json", ...(cookie ? { cookie } : {}), ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  })

const sessionCookie = () => `md_session=${encodeURIComponent(auth.newSession())}`

function mockFetch(handler) {
  const calls = []
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init })
    return handler(String(url), init)
  }
  return calls
}

test("session tokens round-trip and reject tampering", () => {
  const t = auth.newSession()
  assert.ok(auth.verify(t))
  const [body, mac] = t.split(".")
  assert.equal(auth.verify(`${body}.${mac.slice(0, -2)}xx`), null)
  assert.equal(auth.verify(`${body}x.${mac}`), null)
  assert.equal(auth.verify(""), null)
})

test("expired session is rejected", () => {
  const t = auth.sign({ exp: Math.floor(Date.now() / 1000) - 10 })
  assert.equal(auth.verify(t), null)
})

test("login rejects a wrong password and accepts the right one", async () => {
  const bad = await login(req("login", { method: "POST", body: { password: "nope" } }))
  assert.equal(bad.status, 401)

  const ok = await login(req("login", { method: "POST", body: { password: "hunter2" } }))
  assert.equal(ok.status, 200)
  const cookie = ok.headers.get("set-cookie")
  assert.match(cookie, /md_session=/)
  assert.match(cookie, /HttpOnly/)
  assert.match(cookie, /Secure/)
})

test("login requires configuration", async () => {
  const saved = process.env.SITE_PASSWORD
  delete process.env.SITE_PASSWORD
  const res = await login(req("login", { method: "POST", body: { password: "x" } }))
  assert.equal(res.status, 500)
  process.env.SITE_PASSWORD = saved
})

test("logout clears the cookie", async () => {
  const res = await logout(req("logout", { method: "POST" }))
  assert.match(res.headers.get("set-cookie"), /Max-Age=0/)
})

test("refresh needs a session", async () => {
  const res = await refresh(req("refresh", { method: "POST" }))
  assert.equal(res.status, 401)
})

test("refresh refuses to stack runs", async () => {
  const calls = mockFetch(async () =>
    new Response(JSON.stringify({ workflow_runs: [{ id: 7, status: "in_progress" }] }), { status: 200 }),
  )
  const res = await refresh(req("refresh", { method: "POST", cookie: sessionCookie() }))
  const body = await res.json()
  assert.equal(body.running, true)
  assert.equal(calls.filter((c) => c.url.includes("/dispatches")).length, 0)
})

test("refresh dispatches with skip_eval when idle", async () => {
  const calls = mockFetch(async (url) => {
    if (url.includes("/runs")) {
      return new Response(JSON.stringify({ workflow_runs: [{ id: 1, status: "completed" }] }), { status: 200 })
    }
    return new Response(null, { status: 204 })
  })
  const res = await refresh(req("refresh", { method: "POST", cookie: sessionCookie() }))
  assert.equal(res.status, 200)
  const dispatch = calls.find((c) => c.url.includes("/dispatches"))
  assert.ok(dispatch, "dispatch was not called")
  const payload = JSON.parse(dispatch.init.body)
  assert.equal(payload.ref, "main")
  assert.equal(payload.inputs.skip_eval, "true")
})

test("favourite validates the id and the session", async () => {
  assert.equal((await favourite(req("favourite", { method: "POST", body: { id: "1" } }))).status, 401)

  const bad = await favourite(req("favourite", { method: "POST", cookie: sessionCookie(), body: { id: "abc" } }))
  assert.equal(bad.status, 400)
})

test("favourite reports a read-only token clearly", async () => {
  mockFetch(async () => new Response("unauthorized", { status: 401 }))
  const res = await favourite(req("favourite", { method: "POST", cookie: sessionCookie(), body: { id: "42" } }))
  assert.equal(res.status, 403)
  assert.match((await res.json()).hint, /write:favourites/)
})

test("favourite proxies to Mastodon and returns the new count", async () => {
  const calls = mockFetch(async () =>
    new Response(JSON.stringify({ favourited: true, favourites_count: 12 }), { status: 200 }),
  )
  const res = await favourite(req("favourite", { method: "POST", cookie: sessionCookie(), body: { id: "42" } }))
  const body = await res.json()
  assert.equal(res.status, 200)
  assert.equal(body.favourites, 12)
  assert.equal(calls[0].url, "https://mas.to/api/v1/statuses/42/favourite")
  assert.equal(calls[0].init.headers.authorization, "Bearer masto-token")
})
