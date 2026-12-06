// Local refresh: rank the timeline in the browser with a small embedding model
// served from this site. Nothing goes to GitHub and the published feed is not
// touched; results replace the local list in place.
//
// - data: /api/feed-data (the OAuth token stays server-side)
// - model: /vendor/... (downloaded once, cached by the browser)
// - vectors: IndexedDB, so a refresh only embeds posts it has not seen
// - the model is only loaded after a successful login (see app.js)

const MODEL_DIR = "paraphrase-multilingual-MiniLM-L12-v2"
const TOP_K = 3
const TOP_N = 20
const BATCH = 8
const DB = "md-embed"
const STORE = "vec"

let extractor = null
const mem = new Map() // text key -> Float32Array
const shownBefore = new Set() // ids already rendered by a local refresh
const LAST_KEY = "md_local_last_v1" // the last local batch, survives a page reload
const SHOWN_KEY = "md_local_shown_v1" // ids this browser already showed in a local batch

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
    /* quota/private mode: local refresh still works, it just will not persist */
  }
}

for (const id of readJSON(SHOWN_KEY, [])) shownBefore.add(id)

function rememberShown(id) {
  shownBefore.add(id)
  writeJSON(SHOWN_KEY, [...shownBefore].slice(-300))
}

function setStatus(text) {
  // the local section has its own line: the top bar keeps the scheduled run time
  const el = document.getElementById("local-status") || document.getElementById("status")
  if (el) el.textContent = text
}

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
  const tx = idb.transaction(STORE, "readwrite")
  const store = tx.objectStore(STORE)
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

// warm the model in the background once the user is logged in
window.mdPreloadModel = () => {
  getExtractor().catch(() => {})
}

// re-render the last local batch after a reload (no fetch, no embeddings)
window.mdRestoreLocal = () => {
  const saved = readJSON(LAST_KEY, null)
  if (!saved || !Array.isArray(saved.items) || !saved.items.length) return
  render(saved.items.map((it) => ({ item: it, score: it.score ?? 0 })), saved.instance, {
    remember: false,
  })
  const box = document.getElementById("local")
  if (box) box.hidden = false
  const when = new Date(saved.at).toLocaleTimeString()
  setStatus(`${when} · ${saved.items.length} 条`)
}

window.mdForgetLocal = () => {
  try {
    localStorage.removeItem(LAST_KEY)
    localStorage.removeItem(SHOWN_KEY)
  } catch {
    /* ignore */
  }
  shownBefore.clear()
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
    const entries = idx.map((i, row) => [keys[i], Float32Array.from(flat.slice(row * dim, (row + 1) * dim))])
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

function render(picks, instance, { remember = true } = {}) {
  const host = document.getElementById("local-list")
  if (!host) return
  host.replaceChildren()
  for (const { item, score } of picks) {
    const title = el("a", { href: item.url, textContent: `@${item.author}: ${(item.text || "(图)").slice(0, 80)}` })
    const fav = el("button", { className: "fav", textContent: "♥" })
    fav.dataset.id = item.id
    const inst = el("a", { className: "inst", href: `${instance}/web/statuses/${item.id}`, target: "_blank", rel: "noopener" })
    inst.textContent = "在实例上打开"
    const meta = el("div", { className: "meta", textContent: `${item.created_at.slice(0, 16)} · ${item.source} · ` })
    meta.append(inst)
    const desc = el("div", { className: "desc" })
    if (item.text) desc.append(el("p", { textContent: item.text }))
    for (const u of item.media.slice(0, 2)) desc.append(el("img", { src: u, loading: "lazy" }))
    host.append(el("li", { dataset: { guid: item.id } }, [title, fav, meta, desc]))
    if (remember) rememberShown(item.id)
  }
  if (remember) {
    writeJSON(LAST_KEY, {
      at: Date.now(),
      instance,
      items: picks.map(({ item, score }) => ({ ...item, score })),
    })
  }
}

// ---------------------------------------------------------------- action

async function refresh() {
  const btn = document.getElementById("refresh")
  const box = document.getElementById("local")
  if (btn) btn.disabled = true
  if (box) box.hidden = false
  try {
    setStatus("拉取…")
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

    // the scheduled list only: #local-list must not be counted as "already shown"
    const feedIds = new Set(
      [...document.querySelectorAll("#feed-list li[data-guid]")].map((li) => li.dataset.guid),
    )
    // drop what the page already shows and what this session already refreshed to;
    // when the pool runs out we say so instead of recycling old posts
    const pool = data.candidates.filter((c) => !feedIds.has(c.id) && !shownBefore.has(c.id))

    if (!pool.length) {
      setStatus("没有更多新候选")
      return
    }

    const host = document.getElementById("local-list")
    if (host) host.replaceChildren(el("li", { className: "meta", textContent: "排序中…" }))
    setStatus("排序中…")

    const texts = [
      ...data.profile.map(itemText),
      ...pool.map(itemText),
    ]
    const vecs = await embedAll(texts, (done, total) => setStatus(`排序中 ${done}/${total}…`))

    const profVecs = data.profile.map((p) => vecs.get(itemText(p))).filter(Boolean)
    const scored = pool.map((item) => {
      const v = vecs.get(itemText(item))
      if (!v || !profVecs.length) return { item, score: -1 }
      const sims = profVecs.map((p) => cosine(v, p)).sort((a, b) => b - a)
      const top = sims.slice(0, Math.min(TOP_K, sims.length))
      return { item, score: top.reduce((a, b) => a + b, 0) / top.length }
    })
    scored.sort((a, b) => b.score - a.score)
    render(scored.slice(0, TOP_N), data.instance || document.body.dataset.instance || "")

    const when = new Date(data.fetchedAt).toLocaleTimeString()
    setStatus(`${when} · ${Math.min(TOP_N, scored.length)} 条`)
  } catch (e) {
    setStatus(`刷新失败：${String(e.message || e).slice(0, 80)}`)
  } finally {
    if (btn) btn.disabled = false
  }
}

document.getElementById("refresh")?.addEventListener("click", refresh)
