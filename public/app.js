// Progressive enhancement for the generated page: Mastodon login state and the
// favourite buttons (including items rendered later by the local refresh).
(() => {
  const bar = document.getElementById("bar")
  if (!bar) return
  const statusEl = document.getElementById("status")
  const loginLink = document.getElementById("login")
  const logoutBtn = document.getElementById("logout")
  const refreshBtn = document.getElementById("refresh")

  const api = (path, opts = {}) =>
    fetch(`/api/${path}`, {
      credentials: "same-origin",
      headers: { "content-type": "application/json" },
      ...opts,
    })

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text
  }

  function render(state) {
    const authed = Boolean(state.authed)
    if (loginLink) loginLink.hidden = authed
    if (logoutBtn) logoutBtn.hidden = !authed
    if (refreshBtn) refreshBtn.hidden = !authed

    if (authed) {
      // the model is only warmed up once we know the session is valid
      window.mdPreloadModel?.()
      // bring back the last local batch so a reload does not lose it
      window.mdRestoreLocal?.()
    }

    const run = state.run
    if (!run) {
      setStatus("")
      return
    }
    const when = new Date(run.created_at).toLocaleString()
    const running = ["in_progress", "queued"].includes(run.status)
    setStatus(running ? "更新中…" : when)
  }

  async function poll(attempt = 0) {
    try {
      const res = await api("status")
      if (!res.ok) throw new Error(String(res.status))
      render(await res.json())
    } catch {
      if (attempt < 1) {
        await sleep(800)
        return poll(attempt + 1)
      }
      // stay quiet: a flaky status call must not break login or refresh
      setStatus("")
      if (loginLink) loginLink.hidden = false
      if (refreshBtn) refreshBtn.hidden = true
    }
  }

  logoutBtn?.addEventListener("click", async () => {
    await api("logout", { method: "POST", body: "{}" })
    window.mdForgetLocal?.()
    location.reload()
  })

  // delegated click, so it also works for locally rendered ♥ buttons
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest?.("button.fav")
    if (!btn) return
    const id = btn.dataset.id
    if (!id) return
    const was = btn.classList.contains("on")
    btn.classList.toggle("on", !was)
    try {
      const res = await api("favourite", { method: "POST", body: JSON.stringify({ id }) })
      if (!res.ok) {
        btn.classList.toggle("on", was)
        const data = await res.json().catch(() => ({}))
        setStatus(res.status === 401 ? "请先登录" : data.error || "收藏失败")
      }
    } catch {
      btn.classList.toggle("on", was)
      setStatus("收藏失败")
    }
  })

  poll()
})()
