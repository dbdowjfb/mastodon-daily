// GET /api/auth/callback?code=&state= -> exchange the code for a token, verify
// the account, and store the token encrypted in the session cookie.
import {
  clearedState,
  json,
  mastodonBase,
  newSession,
  readState,
  redirectUri,
  sessionCookie,
} from "./_auth.mjs"

export default async (req) => {
  if (req.method !== "GET") return json({ error: "method not allowed" }, 405)

  const url = new URL(req.url)
  const code = url.searchParams.get("code")
  const state = url.searchParams.get("state")
  const payload = readState(req)
  if (!code || !state || !payload || payload.state !== state) {
    return json(
      {
        error: "bad or expired state",
        hint: "start again at /api/auth/login",
        saw_code: Boolean(code),
        saw_state: Boolean(state),
        has_state_cookie: Boolean(payload),
        state_matches: Boolean(payload && payload.state === state),
      },
      400,
    )
  }

  const base = mastodonBase()
  const form = new URLSearchParams({
    grant_type: "authorization_code",
    code,
    client_id: process.env.OAUTH_CLIENT_ID || "",
    client_secret: process.env.OAUTH_CLIENT_SECRET || "",
    redirect_uri: redirectUri(),
    scope: process.env.OAUTH_SCOPE || "read write:favourites",
  })

  let token
  try {
    const res = await fetch(`${base}/oauth/token`, {
      method: "POST",
      headers: { "content-type": "application/x-www-form-urlencoded" },
      body: form.toString(),
    })
    if (!res.ok) return json({ error: "token exchange failed", status: res.status }, 502)
    token = (await res.json()).access_token
  } catch (e) {
    return json({ error: "token exchange failed", detail: String(e).slice(0, 120) }, 502)
  }
  if (!token) return json({ error: "no access token returned" }, 502)

  let acct = ""
  try {
    const res = await fetch(`${base}/api/v1/accounts/verify_credentials`, {
      headers: { authorization: `Bearer ${token}` },
    })
    if (!res.ok) return json({ error: "verify_credentials failed", status: res.status }, 502)
    acct = (await res.json()).acct || ""
  } catch (e) {
    return json({ error: "verify_credentials failed", detail: String(e).slice(0, 120) }, 502)
  }

  // Mastodon returns the local account as just "dbdo" (no @domain), while
  // OWNER_ACCT is usually written "dbdo@mas.to": normalise both to user@host.
  const host = new URL(mastodonBase()).host
  const norm = (a) => {
    const v = String(a || "").trim().toLowerCase()
    return v.includes("@") ? v : `${v}@${host}`
  }
  const owner = (process.env.OWNER_ACCT || "").trim()
  if (owner && norm(acct) !== norm(owner)) {
    return json({ error: "this account is not allowed", acct, owner }, 403)
  }

  const headers = new Headers({ location: "/", "cache-control": "no-store" })
  headers.append("set-cookie", sessionCookie(newSession(acct, token)))
  headers.append("set-cookie", clearedState)
  return new Response(null, { status: 302, headers })
}
