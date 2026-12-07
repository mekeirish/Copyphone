# Copy Phone (projet copyphone, Bexe)
#
# Mode d'emploi :
#  1. Lancez l'application sur le PC : un QR code apparaît.
#  2. Sur le téléphone (même Wi-Fi), scannez le QR code avec l'appareil photo.
#     La page s'ouvre dans le navigateur, rien à installer. Le téléphone retient le code.
#  3. Presse-papiers : tout ce que vous copiez sur le PC est proposé automatiquement
#     au téléphone (bannière « Nouveau texte sur le PC »). Le téléphone peut aussi
#     envoyer son propre texte vers le PC.
#  4. Fichiers : sur le téléphone, choisir un fichier (ou prendre une photo) l'envoie
#     aussitôt au PC, sans étape supplémentaire. Le PC peut aussi mettre des fichiers
#     à disposition pour téléchargement.
#  5. Bouton « ⚙️ Options » (PC) : toujours au premier plan, lancement avec Windows,
#     démarrage réduit dans la barre des tâches.
#  « Nouveau code » invalide les anciens accès : il faut alors rescanner le QR code.
#  Au premier lancement, Windows peut demander l'accès au pare-feu : choisissez « Réseaux privés ».

import os
import re
import sys
import json
import time
import shutil
import socket
import secrets
import winreg
import ctypes
import threading
import itertools
import http.server
from pathlib import Path
from urllib.parse import urlparse, parse_qs, quote

import webview
import pyperclip
import segno

PORT = 18770
MAX_CLIP = 5 * 1024 * 1024
CHUNK = 1024 * 1024
BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOW_TITLE = "Copy Phone"
STARTUP_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_NAME = "CopyPhone"

try:
    FOLDER_DIALOG = webview.FileDialog.FOLDER
    OPEN_DIALOG = webview.FileDialog.OPEN
except AttributeError:
    FOLDER_DIALOG = webview.FOLDER_DIALOG
    OPEN_DIALOG = webview.OPEN_DIALOG

# ----- Fenêtre : premier plan (ctypes / Win32) -----
user32 = ctypes.windll.user32
user32.FindWindowW.restype = ctypes.c_void_p
user32.SetWindowPos.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_uint,
]
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010


def set_topmost(enabled):
    hwnd = user32.FindWindowW(None, WINDOW_TITLE)
    if not hwnd:
        return
    after = ctypes.c_void_p(-1 if enabled else -2)  # HWND_TOPMOST / HWND_NOTOPMOST
    user32.SetWindowPos(hwnd, after, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


def apply_startup_registry(enabled):
    key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, STARTUP_KEY, 0, winreg.KEY_SET_VALUE)
    try:
        if enabled:
            exe = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(sys.argv[0])
            winreg.SetValueEx(key, STARTUP_NAME, 0, winreg.REG_SZ, f'"{exe}"')
        else:
            try:
                winreg.DeleteValue(key, STARTUP_NAME)
            except FileNotFoundError:
                pass
    finally:
        winreg.CloseKey(key)


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<title>Copy Phone</title>
<style>
  :root {
    --bg: #0f1419; --bg2: #1a2332; --bg3: #243044; --border: #2d3a4f;
    --text: #e7ecf3; --text2: #9aa8bc; --accent: #3b82f6; --accent2: #2563eb;
    --ok: #22c55e;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: "Segoe UI", system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text);
    min-height: 100vh; font-size: 15px; -webkit-text-size-adjust: 100%;
    padding: max(16px, env(safe-area-inset-top)) max(16px, env(safe-area-inset-right))
             max(24px, env(safe-area-inset-bottom)) max(16px, env(safe-area-inset-left));
  }
  header { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 14px; flex-wrap: wrap; }
  h1 { font-size: 1.25rem; }
  .pill { font-size: 0.8rem; padding: 6px 11px; border-radius: 999px; background: var(--bg3); color: var(--text2); white-space: nowrap; }
  .pill.on { background: rgba(34, 197, 94, 0.15); color: var(--ok); }
  .card { background: var(--bg2); border: 1px solid var(--border); border-radius: 14px; padding: 14px; margin-bottom: 14px; }
  .card h2 { font-size: 0.9rem; color: var(--text2); font-weight: 500; margin-bottom: 10px; }
  .btn {
    background: var(--accent); color: #fff; border: none; border-radius: 10px; padding: 11px 16px;
    font-size: 0.95rem; font-weight: 500; cursor: pointer; font-family: inherit; text-decoration: none;
    display: inline-flex; align-items: center; justify-content: center; min-height: 48px; text-align: center;
  }
  .btn:hover { background: var(--accent2); }
  .btn:active { transform: scale(0.98); }
  .btn-ghost { background: transparent; border: 1px solid var(--border); color: var(--text2); }
  .btn-ghost:hover { background: var(--bg3); color: var(--text); }
  .btn-sm { padding: 8px 13px; min-height: 38px; font-size: 0.88rem; }
  .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .muted { color: var(--text2); font-size: 0.85rem; line-height: 1.4; }
  .code { font-family: Consolas, monospace; background: var(--bg3); border-radius: 8px; padding: 9px 10px;
    word-break: break-all; font-size: 0.82rem; }
  textarea { width: 100%; background: var(--bg3); border: 1px solid var(--border); color: var(--text);
    border-radius: 10px; padding: 11px; font-size: 1rem; font-family: inherit; min-height: 130px; resize: vertical; }
  .conn { display: flex; gap: 16px; align-items: center; flex-wrap: wrap; }
  .qr-box { background: #fff; border-radius: 14px; padding: 14px; width: 230px; flex-shrink: 0; }
  .qr-box img { width: 100%; height: auto; display: block; image-rendering: pixelated; }
  .conn-info { flex: 1; min-width: 200px; display: flex; flex-direction: column; gap: 10px; }
  .list { display: flex; flex-direction: column; gap: 6px; margin-top: 10px; }
  .item { display: flex; justify-content: space-between; align-items: center; gap: 8px; background: var(--bg3);
    border-radius: 10px; padding: 10px 11px; }
  .item .name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .bar { height: 6px; background: var(--bg3); border-radius: 4px; overflow: hidden; margin-top: 10px; }
  .bar > div { height: 100%; width: 0; background: var(--accent); transition: width 0.2s; }
  #toast { position: fixed; bottom: max(18px, env(safe-area-inset-bottom)); left: 50%; transform: translateX(-50%);
    background: var(--bg3); border: 1px solid var(--border); padding: 11px 18px; border-radius: 12px; display: none;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.45); max-width: 90vw; text-align: center; z-index: 9; }
  #toast.visible { display: block; }
  .hidden { display: none !important; }
  .toggle-row { display: flex; justify-content: space-between; align-items: center; padding: 11px 0; border-bottom: 1px solid var(--border); gap: 12px; }
  .toggle-row:last-child { border-bottom: none; }
  .toggle-row .label { display: flex; flex-direction: column; gap: 2px; }
  .toggle-row .label b { font-size: 0.92rem; font-weight: 500; }
  .toggle-row .label span { font-size: 0.78rem; color: var(--text2); }
  .switch { position: relative; width: 48px; height: 28px; flex-shrink: 0; }
  .switch input { opacity: 0; width: 0; height: 0; position: absolute; }
  .switch .track { position: absolute; inset: 0; background: var(--bg3); border: 1px solid var(--border);
    border-radius: 999px; transition: .2s; cursor: pointer; }
  .switch .track::before { content: ""; position: absolute; width: 22px; height: 22px; left: 2px; top: 2px;
    background: #fff; border-radius: 50%; transition: .2s; box-shadow: 0 1px 3px rgba(0,0,0,.4); }
  .switch input:checked + .track { background: var(--accent); border-color: var(--accent); }
  .switch input:checked + .track::before { transform: translateX(20px); }
  .banner { display: none; background: rgba(59,130,246,0.14); border: 1px solid var(--accent); border-radius: 12px;
    padding: 11px 13px; margin-bottom: 14px; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
  .banner.visible { display: flex; }
  .banner .txt { font-size: 0.9rem; }
</style>
</head>
<body>
<header>
  <h1>📱 Copy Phone</h1>
  <div class="row" style="gap:8px">
    <button class="btn btn-ghost btn-sm hidden" id="options-btn" onclick="toggleOptions()">⚙️ Options</button>
    <span class="pill" id="status"></span>
  </div>
</header>

<!-- Vue PC -->
<div id="desktop-view" class="hidden">
  <div class="card hidden" id="options-panel">
    <h2>Options de l'application</h2>
    <div class="toggle-row">
      <div class="label"><b>Toujours au premier plan</b><span>Garde la fenêtre visible au-dessus des autres</span></div>
      <label class="switch"><input type="checkbox" id="opt-top" onchange="setOption('always_on_top', this.checked)"><span class="track"></span></label>
    </div>
    <div class="toggle-row">
      <div class="label"><b>Lancer au démarrage de Windows</b><span>L'application s'ouvre à l'ouverture de session</span></div>
      <label class="switch"><input type="checkbox" id="opt-startup" onchange="setOption('launch_at_startup', this.checked)"><span class="track"></span></label>
    </div>
    <div class="toggle-row">
      <div class="label"><b>Démarrer réduit</b><span>Minimisée dans la barre des tâches au lancement</span></div>
      <label class="switch"><input type="checkbox" id="opt-min" onchange="setOption('start_minimized', this.checked)"><span class="track"></span></label>
    </div>
  </div>

  <div class="card">
    <h2>Connecter le téléphone</h2>
    <div class="conn">
      <div class="qr-box"><img id="qr" alt="QR code de connexion"></div>
      <div class="conn-info">
        <p class="muted">Scannez ce QR code avec l'appareil photo du téléphone, sur le même Wi-Fi.</p>
        <div class="code" id="conn-url"></div>
        <div class="row">
          <button class="btn btn-ghost btn-sm" onclick="copyAddress()">Copier l'adresse</button>
          <button class="btn btn-ghost btn-sm" onclick="newCode()">Nouveau code</button>
        </div>
      </div>
    </div>
  </div>

  <div class="card">
    <h2>Fichiers reçus du téléphone</h2>
    <div class="code" id="receive-dir"></div>
    <div class="row" style="margin-top:8px">
      <button class="btn btn-ghost btn-sm" onclick="chooseReceiveDir()">Changer le dossier</button>
      <button class="btn btn-ghost btn-sm" onclick="openReceiveDir()">Ouvrir le dossier</button>
    </div>
    <div class="list" id="received-list"></div>
  </div>

  <div class="card">
    <h2>Fichiers du PC à télécharger sur le téléphone</h2>
    <div class="row">
      <button class="btn" onclick="chooseFiles()">Choisir des fichiers…</button>
      <button class="btn btn-ghost" onclick="clearOutgoing()">Tout retirer</button>
    </div>
    <div class="list" id="outgoing-list"></div>
  </div>

  <div class="card">
    <h2>Presse-papiers du PC</h2>
    <textarea id="pc-clip" readonly placeholder="Cliquez sur « Lire » pour afficher le presse-papiers du PC"></textarea>
    <div class="row" style="margin-top:8px">
      <button class="btn" onclick="readPcClip()">Lire le presse-papiers du PC</button>
    </div>
  </div>
</div>

<!-- Vue téléphone -->
<div id="phone-view" class="hidden">
  <div class="banner" id="clip-banner">
    <span class="txt">📋 Nouveau texte copié sur le PC</span>
    <div class="row" style="gap:6px">
      <button class="btn btn-sm" onclick="getClipFromPc()">Afficher</button>
      <button class="btn btn-ghost btn-sm" onclick="dismissBanner()">Ignorer</button>
    </div>
  </div>

  <div class="card">
    <h2>Presse-papiers</h2>
    <textarea id="phone-clip" placeholder="Écrivez ou collez du texte ici…"></textarea>
    <div class="row" style="margin-top:8px">
      <button class="btn" onclick="sendClipToPc()">Envoyer au PC</button>
      <button class="btn btn-ghost" onclick="getClipFromPc()">Récupérer du PC</button>
      <button class="btn btn-ghost" onclick="copyPhoneClip()">Copier</button>
    </div>
  </div>

  <div class="card">
    <h2>Envoyer des fichiers au PC</h2>
    <p class="muted" style="margin-bottom:10px">La sélection envoie aussitôt, sans étape supplémentaire.</p>
    <div class="row">
      <label class="btn" for="upload-input">Choisir des fichiers</label>
      <button class="btn btn-ghost" type="button" onclick="document.getElementById('capture-input').click()">📷 Photo rapide</button>
    </div>
    <input type="file" id="upload-input" multiple style="display:none">
    <input type="file" id="capture-input" accept="image/*" capture="environment" style="display:none">
    <div class="bar"><div id="upload-bar"></div></div>
    <p class="muted" id="upload-status" style="margin-top:6px"></p>
  </div>

  <div class="card">
    <h2>Fichiers du PC</h2>
    <div class="row"><button class="btn btn-ghost" onclick="loadPhoneFiles(false)">Actualiser</button></div>
    <div class="list" id="phone-files"></div>
  </div>
</div>

<div id="toast"></div>

<script>
const isDesktop = location.hostname === "127.0.0.1" || location.hostname === "localhost";
let TOKEN = "";
let pyReady = false;
let connUrl = "";
let toastTimer = null;

if (!isDesktop) {
  const fromUrl = new URLSearchParams(location.search).get("t");
  try {
    if (fromUrl) localStorage.setItem("copyphone_token", fromUrl);
    TOKEN = fromUrl || localStorage.getItem("copyphone_token") || "";
  } catch (e) {
    TOKEN = fromUrl || "";
  }
  if (fromUrl) history.replaceState(null, "", "/");
}

function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("visible"), 2600);
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function fmt(b) {
  if (b < 1024) return b + " o";
  if (b < 1048576) return (b / 1024).toFixed(1) + " Ko";
  if (b < 1073741824) return (b / 1048576).toFixed(1) + " Mo";
  return (b / 1073741824).toFixed(2) + " Go";
}

function renderList(id, items, emptyText) {
  const el = document.getElementById(id);
  el.innerHTML = items.length ? items.join("") : `<p class="muted">${esc(emptyText)}</p>`;
}

function setStatus(online, text) {
  const pill = document.getElementById("status");
  pill.textContent = text;
  pill.classList.toggle("on", !!online);
}

// ===== Vue PC (pywebview) =====
async function call(method, args = [], quiet = false) {
  if (!pyReady) return null;
  try {
    const res = await window.pywebview.api[method](...args);
    if (res && res.ok) return res.data;
    if (!quiet) toast("Erreur : " + String((res && res.error) || "inconnue"));
    return null;
  } catch (e) {
    if (!quiet) toast(String(e));
    return null;
  }
}

function applyInfo(info) {
  connUrl = info.url;
  document.getElementById("qr").src = info.qr;
  document.getElementById("conn-url").textContent = info.url;
  document.getElementById("receive-dir").textContent = info.receive_dir;
}

function toggleOptions() {
  document.getElementById("options-panel").classList.toggle("hidden");
}

async function loadOptions() {
  const o = await call("get_options", [], true);
  if (!o) return;
  document.getElementById("opt-top").checked = !!o.always_on_top;
  document.getElementById("opt-startup").checked = !!o.launch_at_startup;
  document.getElementById("opt-min").checked = !!o.start_minimized;
}

async function setOption(key, value) {
  const r = await call("set_option", [key, value]);
  if (!r) { await loadOptions(); return; }
  toast("Option mise à jour");
}

let lastFromPhoneVersion = null;

async function initDesktop() {
  document.getElementById("desktop-view").classList.remove("hidden");
  document.getElementById("options-btn").classList.remove("hidden");
  const info = await call("get_info");
  if (info) applyInfo(info);
  loadOptions();
  refreshState();
  setInterval(refreshState, 1500);
}

async function refreshState() {
  const st = await call("get_state", [], true);
  if (!st) return;
  setStatus(st.connected, st.connected ? "● Téléphone connecté" : "En attente du téléphone");
  if (lastFromPhoneVersion !== null && st.clip_from_phone_version > lastFromPhoneVersion) {
    toast("📋 Texte reçu du téléphone");
  }
  lastFromPhoneVersion = st.clip_from_phone_version;
  renderList("received-list",
    st.received.map(n => `<div class="item"><span class="name">${esc(n)}</span></div>`),
    "Aucun fichier reçu pour l'instant");
  renderList("outgoing-list",
    st.outgoing.map(f => `<div class="item">
      <span class="name">${esc(f.name)} <span class="muted">${fmt(f.size)}</span></span>
      <button class="btn btn-ghost btn-sm" onclick="removeOutgoing(${f.id})">Retirer</button>
    </div>`),
    "Aucun fichier sélectionné");
}

async function copyAddress() {
  if (!connUrl) return;
  const done = await call("write_clip", [connUrl]);
  if (done) toast("Adresse copiée dans le presse-papiers du PC");
}

async function newCode() {
  const info = await call("new_code");
  if (info) {
    applyInfo(info);
    toast("Nouveau code créé : rescannez le QR code sur le téléphone");
  }
}

async function chooseReceiveDir() {
  const r = await call("choose_receive_dir");
  if (r) document.getElementById("receive-dir").textContent = r.receive_dir;
}

async function openReceiveDir() {
  await call("open_receive_dir");
}

async function chooseFiles() {
  const r = await call("choose_files");
  if (r && r.added) toast(`${r.added} fichier(s) ajouté(s)`);
  refreshState();
}

async function removeOutgoing(id) {
  await call("remove_outgoing", [id]);
  refreshState();
}

async function clearOutgoing() {
  await call("clear_outgoing");
  refreshState();
}

async function readPcClip() {
  const r = await call("read_clip");
  if (r) document.getElementById("pc-clip").value = r.text;
}

// ===== Vue téléphone (HTTP) =====
async function httpJson(method, path, body, quiet = false) {
  if (!TOKEN) {
    setStatus(false, "Scannez le QR code du PC");
    if (!quiet) toast("Scannez le QR code affiché sur le PC");
    return null;
  }
  const sep = path.includes("?") ? "&" : "?";
  const options = { method, cache: "no-store" };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  try {
    const res = await fetch(path + sep + "t=" + encodeURIComponent(TOKEN), options);
    const data = await res.json();
    if (res.status === 403) throw new Error("Code expiré : rescannez le QR code du PC");
    if (!res.ok || !data.ok) throw new Error(data.error || "Erreur " + res.status);
    setStatus(true, "● Connecté au PC");
    return data.data;
  } catch (e) {
    setStatus(false, "Hors ligne");
    if (!quiet) toast(String(e.message || e));
    return null;
  }
}

async function copyLocal(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      toast("Copié sur le téléphone");
      return true;
    }
  } catch (e) {}
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  ta.setSelectionRange(0, text.length);
  const done = document.execCommand("copy");
  ta.remove();
  toast(done ? "Copié sur le téléphone" : "Copie impossible : maintenez le doigt sur le texte");
  return done;
}

function copyPhoneClip() {
  const text = document.getElementById("phone-clip").value;
  if (!text) return toast("Rien à copier");
  copyLocal(text);
}

let knownClipVersion = 0;
let pendingClipVersion = 0;

async function initPhoneClipSync() {
  const r = await httpJson("GET", "/api/clip/version", undefined, true);
  if (r) { knownClipVersion = r.version; pendingClipVersion = r.version; }
}

async function pollClipVersion() {
  const r = await httpJson("GET", "/api/clip/version", undefined, true);
  if (r && r.version > knownClipVersion && r.version !== pendingClipVersion) {
    pendingClipVersion = r.version;
    document.getElementById("clip-banner").classList.add("visible");
  }
}

function dismissBanner() {
  knownClipVersion = pendingClipVersion;
  document.getElementById("clip-banner").classList.remove("visible");
}

async function sendClipToPc() {
  const text = document.getElementById("phone-clip").value;
  if (!text) return toast("Écrivez ou collez du texte d'abord");
  const r = await httpJson("POST", "/api/clip", { text });
  if (r) {
    toast("Texte envoyé au presse-papiers du PC");
    knownClipVersion = r.version;
    pendingClipVersion = r.version;
    document.getElementById("clip-banner").classList.remove("visible");
  }
}

async function getClipFromPc() {
  const r = await httpJson("GET", "/api/clip");
  if (r) {
    document.getElementById("phone-clip").value = r.text;
    copyLocal(r.text);
    knownClipVersion = r.version;
    pendingClipVersion = r.version;
    document.getElementById("clip-banner").classList.remove("visible");
  }
}

async function loadPhoneFiles(quiet = true) {
  const files = await httpJson("GET", "/api/files", undefined, quiet);
  if (!files) return;
  renderList("phone-files",
    files.map(f => `<div class="item">
      <span class="name">${esc(f.name)} <span class="muted">${fmt(f.size)}</span></span>
      <a class="btn btn-sm" href="/api/file/${f.id}?t=${encodeURIComponent(TOKEN)}" download>Télécharger</a>
    </div>`),
    "Aucun fichier mis à disposition par le PC");
}

function uploadOne(file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/upload?t=${encodeURIComponent(TOKEN)}&name=${encodeURIComponent(file.name)}`);
    xhr.upload.onprogress = e => {
      if (e.lengthComputable) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText || "{}"); } catch (e) {}
      if (xhr.status === 403) reject(new Error("Code expiré : rescannez le QR code du PC"));
      else if (xhr.status === 200 && data.ok) resolve(data.data);
      else reject(new Error(data.error || "Échec de l'envoi"));
    };
    xhr.onerror = () => reject(new Error("Connexion impossible"));
    xhr.send(file);
  });
}

async function uploadFileList(fileList) {
  const files = Array.from(fileList || []);
  const status = document.getElementById("upload-status");
  const bar = document.getElementById("upload-bar");
  if (!TOKEN) return toast("Scannez d'abord le QR code du PC");
  if (!files.length) return;
  let done = 0;
  for (const file of files) {
    status.textContent = `Envoi ${done + 1}/${files.length} : ${file.name}`;
    try {
      await uploadOne(file, p => { bar.style.width = Math.round(p * 100) + "%"; });
    } catch (e) {
      status.textContent = "Interrompu : " + e.message;
      toast(e.message);
      return;
    }
    done++;
  }
  bar.style.width = "100%";
  status.textContent = `${done} fichier(s) envoyé(s) au PC`;
  setTimeout(() => { bar.style.width = "0"; }, 1200);
}

document.getElementById("upload-input").addEventListener("change", e => {
  uploadFileList(e.target.files);
  e.target.value = "";
});
document.getElementById("capture-input").addEventListener("change", e => {
  uploadFileList(e.target.files);
  e.target.value = "";
});

// ===== Démarrage =====
function startDesktop() {
  pyReady = true;
  initDesktop();
}

if (isDesktop) {
  if (window.pywebview && window.pywebview.api) startDesktop();
  else window.addEventListener("pywebviewready", startDesktop);
} else {
  document.getElementById("phone-view").classList.remove("hidden");
  if (!TOKEN) {
    setStatus(false, "Scannez le QR code du PC");
    toast("Ouvrez la page en scannant le QR code affiché sur le PC");
  } else {
    loadPhoneFiles(true);
    initPhoneClipSync();
    setInterval(() => loadPhoneFiles(true), 6000);
    setInterval(pollClipVersion, 4000);
  }
}
</script>
</body>
</html>
"""


def ok(data=None):
    return {"ok": True, "data": data}


def err(message):
    print(f"Erreur: {message}")
    return {"ok": False, "error": message}


def lan_ip():
    # Adresse IP utilisée pour sortir sur le réseau local (aucune donnée n'est envoyée)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def free_path(folder, name):
    target = Path(folder) / name
    if not target.exists():
        return target
    stem, suffix = Path(name).stem, Path(name).suffix
    n = 2
    while True:
        target = Path(folder) / f"{stem} ({n}){suffix}"
        if not target.exists():
            return target
        n += 1


class Api:
    def __init__(self):
        self._window = None
        self._dir = Path(os.getenv("APPDATA", str(Path.home()))) / "copyphone"
        self._dir.mkdir(parents=True, exist_ok=True)
        self._file = self._dir / "settings.json"
        self._settings = {
            "receive_dir": str(Path.home() / "Downloads"),
            "token": "",
            "always_on_top": False,
            "launch_at_startup": False,
            "start_minimized": False,
        }
        self._load()
        if not self._settings.get("token"):
            self._settings["token"] = secrets.token_urlsafe(12)
            self._save()
        self.token = self._settings["token"]
        self.last_seen = 0.0
        self._outgoing = {}
        self._counter = itertools.count(1)
        self._received = []
        self._lock = threading.Lock()
        self._last_clip_value = None
        self._clip_version = 0
        self._from_phone_version = 0
        threading.Thread(target=self._watch_clipboard, daemon=True).start()

    def _load(self):
        if self._file.exists():
            try:
                with open(self._file, "r", encoding="utf-8") as f:
                    self._settings.update(json.load(f))
            except Exception as e:
                print(f"Erreur chargement settings: {e}")

    def _save(self):
        try:
            with open(self._file, "w", encoding="utf-8") as f:
                json.dump(self._settings, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"Erreur sauvegarde settings: {e}")

    def set_window(self, window):
        self._window = window

    def _watch_clipboard(self):
        # Surveille le presse-papiers du PC (toute copie, pas seulement via cette app)
        try:
            with self._lock:
                self._last_clip_value = pyperclip.paste()
        except Exception:
            pass
        while True:
            time.sleep(1.5)
            try:
                current = pyperclip.paste()
            except Exception:
                continue
            with self._lock:
                if current != self._last_clip_value:
                    self._last_clip_value = current
                    self._clip_version += 1

    # ----- Options de l'application -----
    def get_options(self):
        return ok(self._public_options())

    def set_option(self, key, value):
        if key not in ("always_on_top", "launch_at_startup", "start_minimized"):
            return err("Option inconnue")
        value = bool(value)
        try:
            if key == "always_on_top":
                set_topmost(value)
            elif key == "launch_at_startup":
                apply_startup_registry(value)
            self._settings[key] = value
            self._save()
            return ok(self._public_options())
        except Exception as e:
            return err(str(e))

    def _public_options(self):
        return {
            "always_on_top": bool(self._settings.get("always_on_top", False)),
            "launch_at_startup": bool(self._settings.get("launch_at_startup", False)),
            "start_minimized": bool(self._settings.get("start_minimized", False)),
        }

    def _apply_startup_options(self):
        for _ in range(40):
            if user32.FindWindowW(None, WINDOW_TITLE):
                break
            time.sleep(0.05)
        if self._settings.get("always_on_top"):
            set_topmost(True)
        if self._settings.get("start_minimized") and self._window:
            try:
                self._window.minimize()
            except Exception as e:
                print(f"Erreur minimisation: {e}")

    # ----- Fonctions appelées depuis la fenêtre du PC -----
    def get_info(self):
        url = f"http://{lan_ip()}:{PORT}/?t={self.token}"
        qr = segno.make(url, error="q").png_data_uri(scale=10, border=3, dark="#000000", light="#ffffff")
        return ok({"url": url, "qr": qr, "receive_dir": self._settings["receive_dir"]})

    def new_code(self):
        self.token = secrets.token_urlsafe(12)
        self._settings["token"] = self.token
        self._save()
        return self.get_info()

    def choose_receive_dir(self):
        try:
            result = self._window.create_file_dialog(FOLDER_DIALOG)
            if result:
                self._settings["receive_dir"] = result[0]
                self._save()
            return ok({"receive_dir": self._settings["receive_dir"]})
        except Exception as e:
            return err(str(e))

    def open_receive_dir(self):
        try:
            folder = self._settings["receive_dir"]
            Path(folder).mkdir(parents=True, exist_ok=True)
            os.startfile(folder)
            return ok(True)
        except Exception as e:
            return err(str(e))

    def choose_files(self):
        try:
            result = self._window.create_file_dialog(OPEN_DIALOG, allow_multiple=True)
            added = 0
            with self._lock:
                for path in result or []:
                    if os.path.isfile(path):
                        self._outgoing[next(self._counter)] = {
                            "path": path,
                            "name": os.path.basename(path),
                            "size": os.path.getsize(path),
                        }
                        added += 1
            return ok({"added": added})
        except Exception as e:
            return err(str(e))

    def remove_outgoing(self, item_id):
        with self._lock:
            self._outgoing.pop(int(item_id), None)
        return ok(True)

    def clear_outgoing(self):
        with self._lock:
            self._outgoing.clear()
        return ok(True)

    def get_state(self):
        with self._lock:
            outgoing = [{"id": i, "name": v["name"], "size": v["size"]} for i, v in self._outgoing.items()]
            received = list(reversed(self._received[-30:]))
            from_phone_version = self._from_phone_version
        connected = (time.time() - self.last_seen) < 15
        return ok({
            "outgoing": outgoing,
            "received": received,
            "connected": connected,
            "clip_from_phone_version": from_phone_version,
        })

    def read_clip(self):
        try:
            return ok({"text": pyperclip.paste()})
        except Exception as e:
            return err(str(e))

    def write_clip(self, text):
        try:
            pyperclip.copy(str(text))
            with self._lock:
                self._last_clip_value = str(text)
            return ok(True)
        except Exception as e:
            return err(str(e))

    # ----- Fonctions appelées par le téléphone (via HTTP) -----
    def http_get_clip(self):
        try:
            with self._lock:
                version = self._clip_version
            return ok({"text": pyperclip.paste(), "version": version})
        except Exception as e:
            return err(str(e))

    def http_get_clip_version(self):
        with self._lock:
            return ok({"version": self._clip_version})

    def http_set_clip(self, text):
        try:
            pyperclip.copy(text)
            with self._lock:
                self._last_clip_value = text
                self._clip_version += 1
                self._from_phone_version += 1
                version = self._clip_version
            return ok({"version": version})
        except Exception as e:
            return err(str(e))

    def http_list_files(self):
        with self._lock:
            return ok([{"id": i, "name": v["name"], "size": v["size"]} for i, v in self._outgoing.items()])

    def http_get_file(self, item_id):
        with self._lock:
            return self._outgoing.get(item_id)

    def http_save_upload(self, name, stream, length):
        try:
            folder = Path(self._settings["receive_dir"])
            folder.mkdir(parents=True, exist_ok=True)
            safe = BAD_CHARS.sub("_", os.path.basename(name)).strip() or "fichier"
            target = free_path(folder, safe)
            remaining = length
            with open(target, "wb") as f:
                while remaining > 0:
                    chunk = stream.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    remaining -= len(chunk)
            with self._lock:
                self._received.append(target.name)
            print(f"Reçu : {target}")
            return ok(target.name)
        except Exception as e:
            return err(str(e))


def make_handler(api):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _send(self, code, content_type, body):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(code, "application/json; charset=utf-8", body)

        def _authorized(self, qs):
            given = qs.get("t", [""])[0].encode("utf-8")
            if secrets.compare_digest(given, api.token.encode("utf-8")):
                api.last_seen = time.time()
                return True
            return False

        def do_GET(self):
            url = urlparse(self.path)
            path, qs = url.path, parse_qs(url.query)
            if path in ("/", "/index.html"):
                return self._send(200, "text/html; charset=utf-8", HTML_PAGE.encode("utf-8"))
            if not self._authorized(qs):
                return self._json(403, err("Code d'accès invalide"))
            if path == "/api/clip":
                return self._json(200, api.http_get_clip())
            if path == "/api/clip/version":
                return self._json(200, api.http_get_clip_version())
            if path == "/api/files":
                return self._json(200, api.http_list_files())
            match = re.fullmatch(r"/api/file/(\d+)", path)
            if match:
                item = api.http_get_file(int(match.group(1)))
                if not item or not os.path.isfile(item["path"]):
                    return self._json(404, err("Fichier introuvable"))
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(os.path.getsize(item["path"])))
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(item["name"]))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(item["path"], "rb") as f:
                    shutil.copyfileobj(f, self.wfile)
                return
            self._json(404, err("Introuvable"))

        def do_POST(self):
            url = urlparse(self.path)
            path, qs = url.path, parse_qs(url.query)
            length = int(self.headers.get("Content-Length") or 0)
            if not self._authorized(qs):
                return self._json(403, err("Code d'accès invalide"))
            if path == "/api/clip":
                if length > MAX_CLIP:
                    return self._json(413, err("Texte trop long"))
                try:
                    data = json.loads(self.rfile.read(length) or b"{}")
                except Exception:
                    return self._json(400, err("Données invalides"))
                return self._json(200, api.http_set_clip(str(data.get("text", ""))))
            if path == "/api/upload":
                name = qs.get("name", ["fichier"])[0]
                return self._json(200, api.http_save_upload(name, self.rfile, length))
            self._json(404, err("Introuvable"))

    return Handler


def main():
    api = Api()
    try:
        server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(api))
    except OSError as e:
        print(f"Impossible de démarrer le serveur sur le port {PORT} : {e}")
        print("Fermez l'autre instance de Copy Phone et relancez.")
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Serveur prêt sur le port {PORT}")

    window = webview.create_window(
        WINDOW_TITLE,
        url=f"http://127.0.0.1:{PORT}/",
        js_api=api,
        width=680,
        height=820,
        min_size=(520, 560),
        text_select=True,
    )
    api.set_window(window)
    webview.start(api._apply_startup_options)


if __name__ == "__main__":
    main()