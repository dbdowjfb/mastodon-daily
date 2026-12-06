// Local refresh: rank the timeline in the browser with a small embedding model
// served from this site. Nothing goes to GitHub and the published feed is not
// touched. New batches are added to the ones already shown, never replacing them.
//
// - data: /api/feed-data (the OAuth token stays server-side)
// - model: /vendor/... (downloaded once, cached by the browser)
// - vectors: IndexedDB, so a refresh only embeds posts it has not seen
// - the batch (and the ids already shown) survive a page reload

const MODEL_DIR = "paraphrase-multilingual-MiniLM-L12-v2"
const TOP_K = 3
const TOP_N = 20
const MAX_KEPT = 60
const BATCH = 8
const DB = "md-embed"
const STORE = "vec"
const LAST_KEY = "md_local_last_v1"
const SHOWN_KEY = "md_local_shown_v1"

let extractor = null
let batch = [] // accumulated local picks: [{item, score}] newest first
let instance = ""
let autoRan = false
const mem = new Map()
const shownBefore = new Set()

function readJSON(key, fallback) {
  try {
    const raw = localStorage.getItem(key)
    return raw ? JSON.parse(raw) : fallback
  } catch {
    return fallback
  }
}

function writeJSON(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    /* private mode: refresh still works, it just will not persist */
  }
}

function setStatus(text) {
  const el = document.getElementById("local-status") || document.getElementById("status")
  if (el) el.textContent = text
}

for (const id of readJSON(SHOWN_KEY, [])) shownBefore.add(id)

// ---------------------------------------------------------------- IndexedDB

function db() {
  return new Promise((resolve) => {
    const req = indexedDB.open(DB, 1)
    req.onupgradeneeded = () => req.result.createObjectStore(STORE)
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => resolve(null)
  })
}

async function cacheGetMany(keys) {
  const missing = keys.filter((k) => !mem.has(k))
  if (missing.length) {
    const idb = await db()
    if (idb) {
      const found = await new Promise((resolve) => {
        const store = idb.transaction(STORE, "readonly").objectStore(STORE)
        const out = {}
        let left = missing.length
        for (const k of missing) {
          const req = store.get(k)
          req.onsuccess = () => {
            if (req.result) out[k] = req.result
            if (--left === 0) resolve(out)
          }
          req.onerror = () => {
            if (--left === 0) resolve(out)
          }
        }
      })
      for (const [k, v] of Object.entries(found)) mem.set(k, v)
    }
  }
  return keys.map((k) => mem.get(k) || null)
}

async function cacheSetMany(entries) {
  const idb = await db()
  for (const [k, v] of entries) mem.set(k, v)
  if (!idb) return
  const store = idb.transaction(STORE, "readwrite").objectStore(STORE)
  for (const [k, v] of entries) store.put(v, k)
}

// ---------------------------------------------------------------- embeddings

async function getExtractor() {
  if (extractor) return extractor
  const { pipeline, env } = await import("/vendor/transformers.js")
  env.allowRemoteModels = false
  env.allowLocalModels = true
  env.localModelPath = "/vendor/models/"
  env.useBrowserCache = true
  if (env.backends?.onnx?.wasm) env.backends.onnx.wasm.wasmPaths = "/vendor/ort/"
  extractor = await pipeline("feature-extraction", MODEL_DIR, { quantized: true })
  return extractor
}

window.mdPreloadModel = () => {
  getExtractor().catch(() => {})
}

function itemText(it) {
  return [it.text, (it.tags || []).join(" ")].filter(Boolean).join(" ").slice(0, 1000)
}

function keyOf(text) {
  return `${MODEL_DIR}|${text}`
}

async function embedAll(texts, onProgress) {
  const uniq = [...new Set(texts.filter(Boolean))]
  const keys = uniq.map(keyOf)
  const cached = await cacheGetMany(keys)
  const missing = []
  cached.forEach((v, i) => {
    if (!v) missing.push(i)
  })

  for (let start = 0; start < missing.length; start += BATCH) {
    const idx = missing.slice(start, start + BATCH)
    const ext = await getExtractor()
    const out = await ext(idx.map((i) => uniq[i]), { pooling: "mean", normalize: true })
    const dim = out.dims[out.dims.length - 1]
    const flat = out.data
    const entries = idx.map((i, row) => [
      keys[i],
      Float32Array.from(flat.slice(row * dim, (row + 1) * dim)),
    ])
    await cacheSetMany(entries)
    if (onProgress) onProgress(Math.min(start + BATCH, missing.length), missing.length)
  }

  const vecs = await cacheGetMany(keys)
  const byText = new Map()
  uniq.forEach((t, i) => byText.set(t, vecs[i]))
  return byText
}

function cosine(a, b) {
  let s = 0
  for (let i = 0; i < a.length; i++) s += a[i] * b[i]
  return s
}

// ---------------------------------------------------------------- rendering

function el(tag, props = {}, children = []) {
  const node = document.createElement(tag)
  for (const [k, v] of Object.entries(props)) {
    if (k === "dataset") Object.assign(node.dataset, v)
    else if (k in node) node[k] = v
    else node.setAttribute(k, v)
  }
  for (const c of children) node.append(c)
  return node
}

function render() {
  const host = document.getElementById("local-list")
  if (!host) return
  host.replaceChildren()
  for (const { item } of batch) {
    // no title line: the text is shown as plain text, the only link is the permalink
    const who = el("span", { className: "who", textContent: `@${String(item.author || "").replace(/^@/, "")}` })
    const fav = el("button", { className: "fav", textContent: "♥" })
    fav.dataset.id = item.id
    const inst = el("a", {
      className: "inst",
      href: `${instance || document.body.dataset.instance || ""}/web/statuses/${item.id}`,
      target: "_blank",
      rel: "noopener",
      textContent: "在原实例打开",
    })
    const meta = el("div", { className: "meta" })
    meta.append(who, document.createTextNode(" · "), document.createTextNode(`${item.created_at.slice(0, 16)} · ${item.source} · `), inst, document.createTextNode(" "), fav)
    const desc = el("div", { className: "desc" })
    if (item.text) desc.append(el("p", { textContent: item.text }))
    for (const u of item.media.slice(0, 2)) desc.append(el("img", { src: u, loading: "lazy" }))
    host.append(el("li", { dataset: { guid: item.id } }, [meta, desc]))
  }
}

function save() {
  writeJSON(
    LAST_KEY,
    { at: Date.now(), instance, items: batch.map(({ item }) => item) },
  )
  writeJSON(SHOWN_KEY, [...shownBefore].slice(-300))
}

function addPicks(picks) {
  const seen = new Set(batch.map(({ item }) => item.id))
  const fresh = picks.filter(({ item }) => !seen.has(item.id))
  if (!fresh.length) return 0
  batch = [...fresh, ...batch].slice(0, MAX_KEPT)
  for (const { item } of fresh) shownBefore.add(item.id)
  save()
  render()
  const box = document.getElementById("local")
  if (box) box.hidden = false
  return fresh.length
}

function restore() {
  const saved = readJSON(LAST_KEY, null)
  if (!saved || !Array.isArray(saved.items)) return false
  instance = saved.instance || ""
  batch = saved.items.map((it) => ({ item: it, score: it.score ?? 0 }))
  render()
  const box = document.getElementById("local")
  if (box) box.hidden = false
  const when = new Date(saved.at).toLocaleTimeString()
  setStatus(`${when} · ${batch.length} 条`)
  return true
}

window.mdRestoreLocal = () => {
  restore()
  if (!autoRan) {
    autoRan = true
    // a reload should bring in what appeared since the last batch, keeping the old ones
    refresh({ auto: true })
  }
}

window.mdForgetLocal = () => {
  try {
    localStorage.removeItem(LAST_KEY)
    localStorage.removeItem(SHOWN_KEY)
  } catch {
    /* ignore */
  }
  shownBefore.clear()
  batch = []
  render()
}

// ---------------------------------------------------------------- action

async function refresh({ auto = false } = {}) {
  const btn = document.getElementById("refresh")
  if (btn) btn.disabled = true
  if (!auto) {
    const box = document.getElementById("local")
    if (box) box.hidden = false
  }
  try {
    if (!auto) setStatus("拉取…")
    const res = await fetch("/api/feed-data", { credentials: "same-origin", cache: "no-store" })
    if (res.status === 401) {
      setStatus("请先登录")
      const login = document.getElementById("login")
      if (login) login.hidden = false
      return
    }
    const data = await res.json()
    if (!res.ok) {
      setStatus(data.detail || data.error || "拉取失败")
      return
    }
    instance = data.instance || instance

    const feedIds = new Set(
      [...document.querySelectorAll("#feed-list li[data-guid]")].map((li) => li.dataset.guid),
    )
    const inBatch = new Set(batch.map(({ item }) => item.id))
    const pool = data.candidates.filter(
      (c) => !feedIds.has(c.id) && !inBatch.has(c.id) && !shownBefore.has(c.id),
    )
    if (!pool.length) {
      if (!auto) setStatus("没有更多新候选")
      return
    }

    if (!auto) setStatus("排序中…")
    const texts = [...data.profile.map(itemText), ...pool.map(itemText)]
    const vecs = await embedAll(texts, (done, total) => {
      if (!auto) setStatus(`排序中 ${done}/${total}…`)
    })

    const profVecs = data.profile.map((p) => vecs.get(itemText(p))).filter(Boolean)
    const scored = pool.map((item) => {
      const v = vecs.get(itemText(item))
      if (!v || !profVecs.length) return { item, score: -1 }
      const sims = profVecs.map((p) => cosine(v, p)).sort((a, b) => b - a)
      const top = sims.slice(0, Math.min(TOP_K, sims.length))
      return { item, score: top.reduce((a, b) => a + b, 0) / top.length }
    })
    scored.sort((a, b) => b.score - a.score)

    const added = addPicks(scored.slice(0, TOP_N))
    if (added || !auto) {
      const when = new Date().toLocaleTimeString()
      setStatus(`${when} · ${batch.length} 条`)
    }
  } catch (e) {
    if (!auto) setStatus(`刷新失败：${String(e.message || e).slice(0, 80)}`)
  } finally {
    if (btn) btn.disabled = false
  }
}

document.getElementById("refresh")?.addEventListener("click", () => refresh())
