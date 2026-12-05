#!/usr/bin/env python3
"""Vendor transformers.js + the ONNX runtime + the embedding model into public/vendor.

The site has to work without CDN access (the network may need a proxy), and the
model must be cacheable by the browser instead of being re-downloaded. Serving
everything from the same origin solves both.

    python scripts/vendor_model.py

Layout:
    public/vendor/transformers.js        (ESM bundle)
    public/vendor/ort/*.wasm, *.mjs      (onnxruntime-web)
    public/vendor/models/<model>/*       (config, tokenizer, onnx/model_quantized.onnx)

`public/vendor/` is gitignored: it is produced at deploy time (locally by
scripts/deploy_site.sh, in CI via a cached step).
"""
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

import requests

MODEL = os.environ.get("MD_EMBED_MODEL", "Xenova/paraphrase-multilingual-MiniLM-L12-v2")
TRANSFORMERS_VERSION = "2.17.2"
ORT_VERSION = "1.14.0"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "public", "vendor")

MODEL_FILES = (
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "onnx/model_quantized.onnx",
)


def log(*a):
    print("[vendor]", *a, flush=True)


def npm_extract(pkg: str, dest: str):
    """Download a npm tarball and extract it into `dest` (returns the package dir)."""
    with tempfile.TemporaryDirectory() as tmp:
        log(f"npm pack {pkg}")
        subprocess.run(
            ["npm", "pack", pkg, "--pack-destination", tmp, "--silent"],
            check=True, stdout=subprocess.DEVNULL,
        )
        tgz = [f for f in os.listdir(tmp) if f.endswith(".tgz")][0]
        with tarfile.open(os.path.join(tmp, tgz)) as tar:
            tar.extractall(tmp)
        src = os.path.join(tmp, "package")
        os.makedirs(dest, exist_ok=True)
        for name in os.listdir(src):
            s = os.path.join(src, name)
            d = os.path.join(dest, name)
            if os.path.isdir(s):
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copy2(s, d)
        return dest


def download(url: str, path: str):
    if os.path.exists(path) and os.path.getsize(path) > 0:
        log(f"  cached {os.path.relpath(path, ROOT)}")
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    log(f"  GET {url}")
    r = requests.get(url, timeout=120)
    r.raise_for_status()
    with open(path, "wb") as f:
        f.write(r.content)


def main() -> int:
    os.makedirs(OUT, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        pkg = npm_extract(f"@xenova/transformers@{TRANSFORMERS_VERSION}", os.path.join(tmp, "tf"))
        src = os.path.join(pkg, "dist", "transformers.min.js")
        if not os.path.exists(src):
            src = os.path.join(pkg, "dist", "transformers.js")
        shutil.copy2(src, os.path.join(OUT, "transformers.js"))
        log(f"transformers.js <- {os.path.basename(src)}")

        ort = npm_extract(f"onnxruntime-web@{ORT_VERSION}", os.path.join(tmp, "ort"))
        wasm_dir = os.path.join(OUT, "ort")
        os.makedirs(wasm_dir, exist_ok=True)
        copied = 0
        for name in os.listdir(os.path.join(ort, "dist")):
            if name.endswith((".wasm", ".mjs")) and ("wasm" in name or name.endswith(".mjs")):
                shutil.copy2(os.path.join(ort, "dist", name), os.path.join(wasm_dir, name))
                copied += 1
        log(f"ort: {copied} files")

    model_dir = os.path.join(OUT, "models", MODEL.split("/")[-1])
    for name in MODEL_FILES:
        url = f"https://huggingface.co/{MODEL}/resolve/main/{name}"
        try:
            download(url, os.path.join(model_dir, name))
        except Exception as e:
            if name == "special_tokens_map.json":
                continue  # optional
            log(f"  failed {name}: {e}")
            return 1

    total = sum(
        os.path.getsize(os.path.join(dp, f))
        for dp, _, fs in os.walk(OUT)
        for f in fs
    )
    log(f"done: {total / 1e6:.1f} MB in public/vendor")
    return 0


if __name__ == "__main__":
    sys.exit(main())
