// GET /api/auth/login -> redirect to the Mastodon OAuth consent screen.
import crypto from "node:crypto"

import { json, mastodonBase, redirect, redirectUri, stateCookie } from "./_auth.mjs"

export default async (req) => {
  if (req.method !== "GET") return json({ error: "method not allowed" }, 405)
  if (!process.env.OAUTH_CLIENT_ID) return json({ error: "OAUTH_CLIENT_ID is not configured" }, 500)

  const state = crypto.randomBytes(16).toString("hex")
  const url = new URL(`${mastodonBase()}/oauth/authorize`)
  url.searchParams.set("response_type", "code")
  url.searchParams.set("client_id", process.env.OAUTH_CLIENT_ID)
  url.searchParams.set("redirect_uri", redirectUri())
  url.searchParams.set("scope", process.env.OAUTH_SCOPE || "read write:favourites")
  url.searchParams.set("state", state)

  return redirect(url.toString(), { "set-cookie": stateCookie(state) })
}
