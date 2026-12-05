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
const feedData = (await import("../../netlify/functions/feed-data.mjs")).default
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

test("callback accepts the bare local acct returned by the instance", async () => {
  const start = await login(req("auth/login"))
  const stateCookie = start.headers.get("set-cookie").split(";")[0]
  const state = new URL(start.headers.get("location")).searchParams.get("state")

  mockFetch(async (url) => {
    if (url.endsWith("/oauth/token")) return new Response(JSON.stringify({ access_token: "t" }), { status: 200 })
    // mas.to returns "dbdo", not "dbdo@mas.to"
    return new Response(JSON.stringify({ acct: "dbdo" }), { status: 200 })
  })

  const res = await callback(req(`auth/callback?code=abc&state=${state}`, { cookie: stateCookie }))
  assert.equal(res.status, 302)
  assert.equal(res.headers.get("location"), "/")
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

test("feed-data needs a session", async () => {
  assert.equal((await feedData(req("feed-data"))).status, 401)
})

test("feed-data normalizes, filters and never leaks the token", async () => {
  const now = new Date().toISOString()
  const old = new Date(Date.now() - 72 * 3600 * 1000).toISOString()
  const status = (id, content, extra = {}) => ({
    id: String(id),
    url: `https://mas.to/@u/${id}`,
    created_at: extra.created_at || now,
    account: { acct: `u${id}`, display_name: `U${id}` },
    content,
    tags: extra.tags || [],
    language: "en",
    media_attachments: extra.media || [],
    favourites_count: 1,
    reblogs_count: 0,
    ...(extra.reblog ? { reblog: extra.reblog } : {}),
  })

  const calls = mockFetch(async (url) => {
    const body = (data) => new Response(JSON.stringify(data), { status: 200 })
    if (url.includes("/verify_credentials")) return body({ id: "1" })
    if (url.includes("/favourites")) return body([status(10, "<p>cats &amp; dogs</p>")])
    if (url.includes("/bookmarks")) return body([status(11, "<p>bookmarked</p>")])
    if (url.includes("/accounts/1/statuses")) return body([status(12, "boosted", { reblog: status(13, "original") })])
    if (url.includes("/timelines/home")) return body([
      status(13, "already engaged"),
      status(14, "<p>fresh home post</p>", { media: [{ preview_url: "https://x/1.jpg" }] }),
      status(15, "too old", { created_at: old }),
    ])
    if (url.includes("/timelines/public")) return body([status(16, "<p>local post</p>", { media: [{ url: "https://x/2.jpg" }] })])
    throw new Error(`unexpected ${url}`)
  })

  const res = await feedData(req("feed-data", { cookie: sessionOf() }))
  assert.equal(res.status, 200)
  const data = await res.json()

  assert.ok(!JSON.stringify(data).includes("masto-token"), "token must not reach the browser")

  const ids = data.candidates.map((c) => c.id)
  assert.ok(ids.includes("14") && ids.includes("16"), "fresh posts kept")
  assert.ok(!ids.includes("13"), "engaged post excluded")
  assert.ok(!ids.includes("15"), "post outside the window excluded")

  const home = data.candidates.find((c) => c.id === "14")
  assert.equal(home.text, "fresh home post")
  assert.deepEqual(home.media, ["https://x/1.jpg"])
  assert.equal(home.source, "home")

  const fav = data.profile.find((p) => p.id === "10")
  assert.equal(fav.text, "cats & dogs")
  // boosts are unwrapped to the original post, which then counts as engaged
  assert.ok(data.profile.find((p) => p.id === "13"), "boost unwrapped to the original")

  assert.ok(calls.length >= 5, "proxied the expected Mastodon reads")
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
