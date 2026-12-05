// POST /api/refresh -> dispatch the full recommendation run.
//
// The heavy work (embeddings, CLIP, local NLLB) happens in GitHub Actions where
// the models are cached; this function only triggers it and returns in < 2s,
// well inside the 10s sync limit. `skip_eval` keeps a manual refresh to ~4 min
// instead of ~7 (the offline eval does not change the feed).
import { ghHeaders, ghRepo, json, requireSession } from "./_auth.mjs"
import { latestRun } from "./status.mjs"

const WORKFLOW = "daily.yml"

export default async (req) => {
  if (req.method !== "POST") return json({ error: "method not allowed" }, 405)
  if (!requireSession(req)) return json({ error: "unauthorized" }, 401)
  if (!process.env.GITHUB_TOKEN) return json({ error: "GITHUB_TOKEN is not configured" }, 500)

  const current = await latestRun().catch(() => null)
  if (current && ["queued", "in_progress"].includes(current.status)) {
    // never stack runs: the UI just keeps polling the one already going
    return json({ ok: false, running: true, run: current })
  }

  const res = await fetch(
    `https://api.github.com/repos/${ghRepo()}/actions/workflows/${WORKFLOW}/dispatches`,
    {
      method: "POST",
      headers: { ...ghHeaders(), "content-type": "application/json" },
      body: JSON.stringify({ ref: "main", inputs: { skip_eval: "true" } }),
    },
  )
  if (res.status !== 204) {
    const text = await res.text().catch(() => "")
    return json({ error: "dispatch failed", status: res.status, detail: text.slice(0, 200) }, 502)
  }
  return json({ ok: true, running: true })
}
