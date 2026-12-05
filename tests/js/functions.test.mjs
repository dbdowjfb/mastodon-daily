// Offline tests for the Netlify functions (no network, no Netlify runtime).
// run: node --test tests/js/*.test.mjs
import assert from "node:assert/strict"
import test from "node:test"

process.env.SESSION_SECRET = "test-secret"
process.env.OAUTH_CLIENT_ID = "cid"
process.env.OAUTH_CLIENT_SECRET = "csecret"
process.env.OWNER_ACCT = "dbdo@mas.to"
process.env.MASTODON_BASE_URL = "https://mas.to"
process.env.SITE_URL = "https://mstdndaily.netlify.app"
process.env.GITHUB_TOKEN = "gh-token"
process.env.GH_REPO = "owner/repo"

const auth = await import("../../netlify/functions/_auth.mjs")
const login = (await import("../../netlify/functions/auth-login.mjs")).default
const callback = (await import("../../netlify/functions/auth-callback.mjs")).default
const logout = (await import("../../netlify/functions/logout.mjs")).default
const refresh = (await import("../../netlify/functions/refresh.mjs")).default
const favourite = (await import("../../netlify/functions/favourite.mjs")).default

const req = (path, { method = "GET", body, cookie, headers = {} } = {}) =>
  new Request(`http://localhost/api/${path}`, {
    method,
    headers: { "content-type": "application/json", ...(cookie ? { cookie } : {}), ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  })

const sessionOf = (acct = "dbdo@mas.to", token = "masto-token") =>
  `md_session=${encodeURIComponent(auth.newSession(acct, token))}`

function mockFetch(handler) {
  const calls = []
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init })
    return handler(String(url), init)
  }
  return calls
}

test("session cookies are encrypted: round-trip, tamper and expiry", () => {
  const sealed = auth.newSession("dbdo@mas.to", "tok-123")
  const payload = auth.unseal(sealed)
  assert.equal(payload.acct, "dbdo@mas.to")
  assert.equal(payload.token, "tok-123")
  assert.ok(!sealed.includes("tok-123"), "the token must not be readable in the cookie")

  const [ivish] = sealed
  assert.equal(auth.unseal("x" + sealed.slice(1)), null)

  const expired = auth.seal({ acct: "a", token: "b", exp: Math.floor(Date.now() / 1000) - 1 })
  assert.equal(auth.session(req("status", { cookie: `md_session=${encodeURIComponent(expired)}` })), null)
})

test("login redirects to the instance with state + consent url", async () => {
  const res = await login(req("auth/login"))
  assert.equal(res.status, 302)
  const loc = new URL(res.headers.get("location"))
  assert.equal(loc.origin + loc.pathname, "https://mas.to/oauth/authorize")
  assert.equal(loc.searchParams.get("client_id"), "cid")
  assert.equal(loc.searchParams.get("redirect_uri"), "https://mstdndaily.netlify.app/api/auth/callback")
  assert.match(loc.searchParams.get("scope"), /write:favourites/)
  assert.equal(loc.searchParams.get("state").length, 32)

  const state = res.headers.get("set-cookie")
  assert.match(state, /md_state=/)
  assert.match(state, /HttpOnly/)
})

test("callback rejects a missing or mismatched state", async () => {
  const res = await callback(req("auth/callback?code=abc&state=deadbeef"))
  assert.equal(res.status, 400)
})

test("callback exchanges the code and stores the encrypted token", async () => {
  const start = await login(req("auth/login"))
  const stateCookie = start.headers.get("set-cookie").split(";")[0]
  const state = new URL(start.headers.get("location")).searchParams.get("state")

  const calls = mockFetch(async (url) => {
    if (url.endsWith("/oauth/token")) {
      return new Response(JSON.stringify({ access_token: "tok-xyz" }), { status: 200 })
    }
    return new Response(JSON.stringify({ acct: "dbdo@mas.to" }), { status: 200 })
  })

  const res = await callback(
    req(`auth/callback?code=abc&state=${state}`, { cookie: stateCookie }),
  )
  assert.equal(res.status, 302)
  assert.equal(res.headers.get("location"), "/")

  const cookies = res.headers.getSetCookie()
  const session = cookies.find((c) => c.startsWith("md_session="))
  assert.ok(session, "session cookie missing")

  const value = decodeURIComponent(session.split(";")[0].split("=")[1])
  assert.equal(auth.unseal(value).token, "tok-xyz")

  const form = new URLSearchParams(calls.find((c) => c.url.endsWith("/oauth/token")).init.body)
  assert.equal(form.get("grant_type"), "authorization_code")
  assert.equal(form.get("client_secret"), "csecret")
})

test("callback refuses another account", async () => {
  const start = await login(req("auth/login"))
  const stateCookie = start.headers.get("set-cookie").split(";")[0]
  const state = new URL(start.headers.get("location")).searchParams.get("state")

  mockFetch(async (url) => {
    if (url.endsWith("/oauth/token")) {
      return new Response(JSON.stringify({ access_token: "t" }), { status: 200 })
    }
    return new Response(JSON.stringify({ acct: "someoneelse@mas.to" }), { status: 200 })
  })

  const res = await callback(req(`auth/callback?code=abc&state=${state}`, { cookie: stateCookie }))
  assert.equal(res.status, 403)
})

test("logout clears the cookie", async () => {
  const res = await logout(req("logout", { method: "POST" }))
  assert.match(res.headers.get("set-cookie"), /Max-Age=0/)
})

test("refresh needs a session", async () => {
  assert.equal((await refresh(req("refresh", { method: "POST" }))).status, 401)
})

test("refresh refuses to stack runs", async () => {
  const calls = mockFetch(async () =>
    new Response(JSON.stringify({ workflow_runs: [{ id: 7, status: "in_progress" }] }), { status: 200 }),
  )
  const res = await refresh(req("refresh", { method: "POST", cookie: sessionOf() }))
  assert.equal((await res.json()).running, true)
  assert.equal(calls.filter((c) => c.url.includes("/dispatches")).length, 0)
})

test("refresh dispatches with skip_eval when idle", async () => {
  const calls = mockFetch(async (url) => {
    if (url.includes("/runs")) {
      return new Response(JSON.stringify({ workflow_runs: [{ id: 1, status: "completed" }] }), { status: 200 })
    }
    return new Response(null, { status: 204 })
  })
  const res = await refresh(req("refresh", { method: "POST", cookie: sessionOf() }))
  assert.equal(res.status, 200)
  const dispatch = calls.find((c) => c.url.includes("/dispatches"))
  assert.ok(dispatch)
  const payload = JSON.parse(dispatch.init.body)
  assert.equal(payload.ref, "main")
  assert.equal(payload.inputs.skip_eval, "true")
})

test("favourite needs a session and validates the id", async () => {
  assert.equal((await favourite(req("favourite", { method: "POST", body: { id: "1" } }))).status, 401)
  const bad = await favourite(req("favourite", { method: "POST", cookie: sessionOf(), body: { id: "abc" } }))
  assert.equal(bad.status, 400)
})

test("favourite uses the OAuth token from the session", async () => {
  const calls = mockFetch(async () =>
    new Response(JSON.stringify({ favourited: true, favourites_count: 12 }), { status: 200 }),
  )
  const res = await favourite(req("favourite", { method: "POST", cookie: sessionOf(), body: { id: "42" } }))
  const body = await res.json()
  assert.equal(res.status, 200)
  assert.equal(body.favourites, 12)
  assert.equal(calls[0].url, "https://mas.to/api/v1/statuses/42/favourite")
  assert.equal(calls[0].init.headers.authorization, "Bearer masto-token")
})

test("favourite surfaces a scope problem", async () => {
  mockFetch(async () => new Response("unauthorized", { status: 401 }))
  const res = await favourite(req("favourite", { method: "POST", cookie: sessionOf(), body: { id: "42" } }))
  assert.equal(res.status, 403)
  assert.match((await res.json()).hint, /consent/)
})
