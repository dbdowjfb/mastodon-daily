// Progressive enhancement for the generated page: Mastodon login state, the
// last scheduled run, and favourite buttons (including ones added later by the
// local refresh). No framework, no build step; the page works without it.
(() => {
  const bar = document.getElementById("bar")
  if (!bar) return
  const statusEl = document.getElementById("status")
  const loginLink = document.getElementById("login")
  const logoutBtn = document.getElementById("logout")

  const api = (path, opts = {}) =>
    fetch(`/api/${path}`, {
      credentials: "same-origin",
      headers: { "content-type": "application/json" },
      ...opts,
    })

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text
  }

  function render(state) {
    if (loginLink) loginLink.hidden = state.authed
    if (logoutBtn) logoutBtn.hidden = !state.authed
    if (refreshBtn) refreshBtn.hidden = !state.authed

    const run = state.run
    if (!run) {
      if (state.configured === false) setStatus("")
      return
    }
    const when = new Date(run.created_at).toLocaleString()
    const label = ["in_progress", "queued"].includes(run.status)
      ? "GitHub Actions 运行中…"
      : `上次定时更新（GitHub Actions）${when}`
    setStatus(label)
  }

  async function poll() {
    try {
      const res = await api("status")
      const state = await res.json()
      render(state)
      if (state.authed && state.has_cookie === false) {
        setStatus("已登录但会话 cookie 丢失，请重新登录")
        if (loginLink) loginLink.hidden = false
      }
    } catch {
      setStatus("状态查询失败（刷新页面重试）")
      if (loginLink) loginLink.hidden = false
    }
  }

  logoutBtn?.addEventListener("click", async () => {
    await api("logout", { method: "POST", body: "{}" })
    location.reload()
  })

  // delegated: works for ♥ buttons rendered by local-refresh.js too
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
        setStatus(res.status === 401 ? "请先用 Mastodon 登录" : data.error || "收藏失败")
      }
    } catch {
      btn.classList.toggle("on", was)
      setStatus("收藏失败")
    }
  })

  poll()
})()
