// Tiny progressive-enhancement script for the generated index page.
// No framework, no build step: the page works without it, this adds login,
// refresh and favourite on top.
(() => {
  const bar = document.getElementById("bar")
  if (!bar) return
  const statusEl = document.getElementById("status")
  const refreshBtn = document.getElementById("refresh")
  const loginForm = document.getElementById("login")
  const logoutBtn = document.getElementById("logout")

  const api = (path, opts = {}) =>
    fetch(`/api/${path}`, {
      credentials: "same-origin",
      headers: { "content-type": "application/json" },
      ...opts,
    })

  let timer = null

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text
  }

  function render(state) {
    const authed = state.authed
    if (loginForm) loginForm.hidden = authed
    if (logoutBtn) logoutBtn.hidden = !authed
    if (refreshBtn) refreshBtn.hidden = !authed

    const run = state.run
    if (!run) {
      setStatus(state.configured === false ? "未配置 GITHUB_TOKEN" : "还没有运行记录")
      return
    }
    const when = new Date(run.created_at).toLocaleString()
    if (run.status === "in_progress" || run.status === "queued") {
      setStatus(`运行中… ${when}`)
      schedulePoll()
    } else {
      setStatus(`上次运行 ${when} · ${run.conclusion || run.status}`)
    }
  }

  async function poll() {
    try {
      const state = await (await api("status")).json()
      render(state)
      return state
    } catch {
      setStatus("状态查询失败")
      return null
    }
  }

  function schedulePoll() {
    if (timer) return
    timer = setInterval(async () => {
      const state = await poll()
      if (!state || !state.run) return
      if (!["queued", "in_progress"].includes(state.run.status)) {
        clearInterval(timer)
        timer = null
        setTimeout(() => location.reload(), 4000)
      }
    }, 6000)
  }

  refreshBtn?.addEventListener("click", async () => {
    refreshBtn.disabled = true
    setStatus("已提交，等待 runner…")
    try {
      const res = await api("refresh", { method: "POST", body: "{}" })
      if (res.status === 401) {
        setStatus("请先登录")
        if (loginForm) loginForm.hidden = false
        return
      }
      setStatus("运行中…（约 4 分钟）")
      schedulePoll()
    } catch {
      setStatus("提交失败")
    } finally {
      refreshBtn.disabled = false
    }
  })

  loginForm?.addEventListener("submit", async (e) => {
    e.preventDefault()
    const input = loginForm.querySelector("input")
    const res = await api("login", {
      method: "POST",
      body: JSON.stringify({ password: input.value }),
    })
    if (res.ok) {
      input.value = ""
      poll()
    } else {
      setStatus(res.status === 401 ? "密码不对" : "登录失败")
    }
  })

  logoutBtn?.addEventListener("click", async () => {
    await api("logout", { method: "POST", body: "{}" })
    location.reload()
  })

  document.querySelectorAll("button.fav").forEach((btn) => {
    btn.addEventListener("click", async () => {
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
  })

  poll()
})()
