// GET /api/status -> latest workflow run + whether the caller is logged in.
//
// Netlify functions have a 10s sync budget and no persistent disk, so the site
// never runs the model stack: it only reports on the GitHub Actions run that
// does. Models are cached there (actions/cache), never here.
import { ghHeaders, ghRepo, json, session } from "./_auth.mjs"

const WORKFLOW = "daily.yml"

let cached = { at: 0, value: null }

export async function latestRun() {
  if (Date.now() - cached.at < 30000) return cached.value
  const res = await fetch(
    `https://api.github.com/repos/${ghRepo()}/actions/workflows/${WORKFLOW}/runs?per_page=1`,
    // never let the GitHub call make the function slow or time out
    { headers: ghHeaders(), signal: AbortSignal.timeout(3000) },
  )
  if (!res.ok) return null
  const data = await res.json()
  const run = data.workflow_runs?.[0]
  if (!run) return null
  cached = { at: Date.now(), value: null }
  const value = {
    id: run.id,
    status: run.status, // queued | in_progress | completed
    conclusion: run.conclusion,
    created_at: run.created_at,
    html_url: run.html_url,
  }
  cached = { at: Date.now(), value }
  return value
}

export default async (req) => {
  if (req.method !== "GET") return json({ error: "method not allowed" }, 405)

  const raw = req.headers.get("cookie") || ""
  const hasCookie = /(?:^|;\s*)md_session=/.test(raw)
  const s = session(req)
  const run = await latestRun().catch(() => null)
  return json({
    authed: Boolean(s),
    has_cookie: hasCookie,
    cookie_ok: Boolean(s),
    acct: s ? s.acct : null,
    expires_in: s ? s.exp - Math.floor(Date.now() / 1000) : null,
    configured: Boolean(process.env.GITHUB_TOKEN),
    run,
  })
}
