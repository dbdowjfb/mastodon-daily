// Local refresh: rank the timeline in the browser with a small cached embedding
// model. Nothing is sent to GitHub and the published feed is not touched.
//
// - data comes from /api/feed-data (the session's OAuth token stays server-side)
// - the model is fetched once and cached by transformers.js in Cache Storage
// - post embeddings are cached in IndexedDB, so a refresh only embeds new posts
// - the list is re-rendered in place (no page reload)

// Multilingual so zh/ja/en posts are comparable; ~120MB quantized, downloaded
// once and cached by transformers.js (Cache Storage) + our IndexedDB vectors.
const MODEL = "Xenova/paraphrase-multilingual-MiniLM-L12-v2"
const TOP_K = 3 // mean of the k most similar profile posts (mirrors the server)
const TOP_N = 20
const DB = "md-embed"
const STORE = "vec"

let extractor = null
const mem = new Map() // id -> Float32Array (this tab)

const statusEl = () => document.getElementById("status")
function setStatus(text) {
  const el = statusEl()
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

async function cacheGet(key) {
  if (mem.has(key)) return mem.get(key)
  const idb = await db()
  if (!idb) return null
  const value = await new Promise((resolve) => {
    const tx = idb.transaction(STORE, "readonly").objectStore(STORE).get(key)
    tx.onsuccess = () => resolve(tx.result || null)
    tx.onerror = () => resolve(null)
  })
  if (value) mem.set(key, value)
  return value
}

async function cacheSet(key, vec) {
  mem.set(key, vec)
  const idb = await db()
  if (!idb) return
  idb.transaction(STORE, "readwrite").objectStore(STORE).put(vec, key)
}

// ---------------------------------------------------------------- embeddings

async function getExtractor() {
  if (extractor) return extractor
  setStatus("首次加载本地模型（约 120MB，之后走浏览器缓存，不会重复下载）…")
  const { pipeline, env } = await import("https://cdn.jsdelivr.net/npm/@xenova/transformers@2.17.2")
  env.allowLocalModels = false
  env.useBrowserCache = true
  extractor = await pipeline("feature-extraction", MODEL, { quantized: true })
  return extractor
}

function itemText(it) {
  return [it.text, (it.tags || []).join(" ")].filter(Boolean).join(" ").slice(0, 1200)
}

async function embed(text) {
  if (!text) return null
  const key = `${MODEL}|${text}`
  const hit = await cacheGet(key)
  if (hit) return hit
  const ext = await getExtractor()
  const out = await ext(text, { pooling: "mean", normalize: true })
  const vec = Float32Array.from(out.data)
  await cacheSet(key, vec)
  return vec
}

function cosine(a, b) {
  let s = 0
  for (let i = 0; i < a.length; i++) s += a[i] * b[i]
  return s
}

async function rank(profile, candidates) {
  const profVecs = []
  for (const p of profile) {
    const v = await embed(itemText(p))
    if (v) profVecs.push(v)
  }
  const scored = []
  for (const c of candidates) {
    const v = await embed(itemText(c))
    if (!v) {
      scored.push({ item: c, score: -1 })
      continue
    }
    const sims = profVecs.map((p) => cosine(v, p)).sort((a, b) => b - a)
    const top = sims.slice(0, Math.min(TOP_K, sims.length))
    const score = top.length ? top.reduce((a, b) => a + b, 0) / top.length : -1
    scored.push({ item: c, score })
  }
  scored.sort((a, b) => b.score - a.score)
  return scored.slice(0, TOP_N)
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

function render(picks) {
  const host = document.getElementById("local-list")
  if (!host) return
  host.replaceChildren()
  for (const { item, score } of picks) {
    const title = el("a", { href: item.url, textContent: `@${item.author}: ${(item.text || "(图)").slice(0, 80)}` })
    const fav = el("button", { className: "fav", textContent: "♥" })
    fav.dataset.id = item.id
    const meta = el("div", { className: "meta", textContent: `${item.created_at.slice(0, 16)} · ${item.source} · 本地排序 ${score.toFixed(3)}` })
    const desc = el("div", { className: "desc" })
    if (item.text) desc.append(el("p", { textContent: item.text }))
    for (const u of item.media.slice(0, 2)) desc.append(el("img", { src: u, loading: "lazy" }))
    host.append(el("li", { dataset: { guid: item.id } }, [title, fav, meta, desc]))
  }
}

// ---------------------------------------------------------------- action

async function refresh() {
  const btn = document.getElementById("refresh")
  const box = document.getElementById("local")
  if (btn) btn.disabled = true
  try {
    setStatus("拉取候选…")
    const res = await fetch("/api/feed-data", { credentials: "same-origin", cache: "no-store" })
    if (res.status === 401) {
      setStatus("请先用 Mastodon 登录")
      const login = document.getElementById("login")
      if (login) login.hidden = false
      return
    }
    const data = await res.json()
    if (!res.ok) {
      setStatus(data.detail || data.error || "拉取失败")
      return
    }
    if (!data.candidates.length) {
      setStatus("没有新候选（可以先浏览一会儿再来）")
      return
    }
    setStatus(`浏览器内排序 ${data.candidates.length} 条…`)
    const picks = await rank(data.profile, data.candidates)
    render(picks)
    if (box) box.hidden = false
    const when = new Date(data.fetchedAt).toLocaleTimeString()
    setStatus(`本地刷新 ${when} · ${picks.length} 条 · 仅本页，不影响 RSS`)
  } catch (e) {
    setStatus(`本地刷新失败：${String(e).slice(0, 80)}`)
  } finally {
    if (btn) btn.disabled = false
  }
}

document.getElementById("refresh")?.addEventListener("click", refresh)
