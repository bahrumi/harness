"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = MD.esc;

const state = {
  info: null,          // /api/state
  sessions: [],
  current: null,       // sessão aberta (dict com messages)
  es: null,            // EventSource
  running: false,
  attachments: [],     // data URLs
  cards: new Map(),    // call_id -> elemento do cartão
  live: null,          // elemento da resposta em streaming
  liveText: { content: "", thinking: "" },
};

const MODES = [
  ["readonly", "Leitura", "Só lê arquivos; não edita nem roda comandos"],
  ["ask", "Perguntar", "Pergunta antes de editar, rodar comandos ou acessar a internet"],
  ["edits", "Auto-editar", "Edita arquivos da pasta sozinho; pergunta antes de rodar comandos"],
  ["auto", "Automático", "Faz tudo sozinho (só pergunta em comandos perigosos)"],
];
const MODE_NAMES = Object.fromEntries(MODES.map(([id, name]) => [id, name]));

const svg = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
const FOLDER = '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>';
const ICONS = {
  logo: svg('<path d="M5 7l6 5-6 5M13 17h6"/>'),
  plus: svg('<path d="M12 5v14M5 12h14"/>'),
  sliders: svg('<path d="M4 6h8M16 6h4M4 12h2M10 12h10M4 18h10M18 18h2"/><circle cx="14" cy="6" r="2"/><circle cx="8" cy="12" r="2"/><circle cx="16" cy="18" r="2"/>'),
  gear: svg('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3h.1a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8v.1a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>'),
  folder: svg(FOLDER),
  home: svg('<path d="M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6h-6v6H5a1 1 0 0 1-1-1z"/>'),
  up: svg('<path d="M12 19V5M6 11l6-6 6 6"/>'),
  "chev-right": svg('<path d="M10 7l5 5-5 5"/>'),
  "folder-plus": svg(FOLDER + '<path d="M12 10.5v5M9.5 13h5"/>'),
  menu: svg('<path d="M4 7h16M4 12h16M4 17h16"/>'),
  chevron: svg('<path d="M7 10l5 5 5-5"/>'),
  lock: svg('<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>'),
  arrow: svg('<path d="M5 12h14M13 6l6 6-6 6"/>'),
  stop: svg('<rect x="7" y="7" width="10" height="10" rx="1.5" fill="currentColor"/>'),
  compact: svg('<path d="M12 3v7M9 7l3 3 3-3M12 21v-7M9 17l3-3 3 3M4 12h16"/>'),
  check: svg('<path d="M4 12l5 5L20 6"/>'),
  globe: svg('<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3.5 3 14.5 0 18M12 3c-3 3.5-3 14.5 0 18"/>'),
  terminal: svg('<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9l3 3-3 3M13 15h4"/>'),
  file: svg('<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/>'),
  pencil: svg('<path d="M4 20l1-4L16 5l3 3L8 19z"/>'),
  search: svg('<circle cx="11" cy="11" r="6"/><path d="M20 20l-4.5-4.5"/>'),
  image: svg('<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="10" r="1.5"/><path d="M21 16l-5-5-8 8"/>'),
  list: svg('<path d="M9 6h11M9 12h11M9 18h11M4 6h1M4 12h1M4 18h1"/>'),
  chip: svg('<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>'),
};
const TOOL_ICONS = { bash: "terminal", read_file: "file", write_file: "pencil", edit_file: "pencil", list_dir: "folder",
  glob: "search", grep: "search", view_image: "image", screenshot: "image", browser_screenshot: "globe",
  web_fetch: "globe", web_search: "search", todo_write: "list", process_output: "terminal", process_kill: "stop",
  process_list: "terminal" };
$$("[data-icon]").forEach((el) => (el.innerHTML = ICONS[el.dataset.icon] || ""));

const baseName = (p) => (p || "").split(/[\\/]/).filter(Boolean).pop() || p || "";

// ------------------------------------------------------------ API
async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || (opts.body ? "POST" : "GET"),
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function toast(text, ms = 3200) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}

// ------------------------------------------------------------ estado geral
async function loadState() {
  state.info = await api("/api/state");
  const st = $("#ollama-status");
  if (state.info.ollama_error) {
    st.className = "ollama-status bad";
    st.textContent = state.info.settings.backend === "local" ? `${state.info.ollama_error} · harness ${state.info.version}`
      : `${state.info.settings.backend === "openai" ? "Servidor" : "Ollama"} offline · harness ${state.info.version}`;
    st.title = state.info.ollama_error;
  } else {
    st.className = "ollama-status ok";
    st.textContent = `${state.info.ollama} · ${state.info.models.length} modelo(s) · harness ${state.info.version}`;
    st.title = state.info.settings.backend === "openai" ? state.info.settings.openai_url : state.info.settings.ollama_url;
  }
  renderChips();
  const name = (state.info.settings.user_name || "").trim();
  $("#greeting").textContent = name ? `Bem-vindo de volta, ${name}. Por onde começamos?` : "Por onde começamos?";
}

// modelo e modo ficam na própria caixa de mensagem
function renderChips() {
  const s = state.info.settings;
  const localName = s.backend === "local" && ((state.info.models || []).find((m) => m.name === s.local_model) || {}).label;
  $("#model-btn .v").textContent = s.backend === "local" ? (localName || "escolher modelo")
    : s.model ? s.model.split("/").pop() : "escolher modelo";
  $("#model-btn").title = `Modelo: ${s.model || "nenhum"}`;
  $("#mode-btn .v").textContent = MODE_NAMES[s.mode] || s.mode;
}

function openMenu(anchor, items, onPick) {
  const m = $("#menu");
  if (!m.classList.contains("hidden") && m._anchor === anchor) { closeMenu(); return; }
  m._anchor = anchor;
  m.innerHTML = "";
  for (const it of items) {
    const b = document.createElement("button");
    b.className = it.on ? "on" : "";
    b.innerHTML = `<span class="l">${esc(it.label)}</span>${it.hint ? `<span class="h">${esc(it.hint)}</span>` : ""}`;
    b.onclick = () => { closeMenu(); onPick(it.value); };
    m.appendChild(b);
  }
  m.classList.remove("hidden");
  const r = anchor.getBoundingClientRect();
  m.style.left = Math.max(8, Math.min(r.left, innerWidth - m.offsetWidth - 8)) + "px";
  m.style.top = (r.top - m.offsetHeight - 6 > 8 ? r.top - m.offsetHeight - 6 : r.bottom + 6) + "px";
}
function closeMenu() {
  $("#menu").classList.add("hidden");
  $("#menu")._anchor = null;
}

function modelLabel(m) {
  const caps = m.capabilities || [];
  const tags = [];
  if (caps.includes("vision")) tags.push("👁");
  if (caps.includes("thinking")) tags.push("💭");
  if (m.capabilities && !caps.includes("tools")) tags.push("(sem tools)");
  const ctx = m.context_length ? ` · ${Math.round(m.context_length / 1024)}k ctx` : "";
  return `${m.name}${m.parameter_size ? " · " + m.parameter_size : ""}${ctx} ${tags.join(" ")}`;
}

function fillModelSelect(sel, value) {
  const cur = value ?? state.info.settings.model;
  const models = state.info.models || [];
  sel.innerHTML = "";
  if (!models.length) sel.add(new Option(cur || "nenhum modelo", cur || ""));
  for (const m of models) sel.add(new Option(modelLabel(m), m.name));
  if (cur && !models.some((m) => m.name === cur)) sel.add(new Option(`${cur} (não instalado)`, cur));
  sel.value = cur || "";
}

async function saveSettings(changes) {
  const r = await api("/api/settings", { body: changes });
  state.info.settings = r.settings;
  return r.settings;
}

// ------------------------------------------------------------ sessões
async function loadSessions() {
  state.sessions = (await api("/api/sessions")).sessions;
  renderSessionList();
}

function ago(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "agora";
  if (s < 3600) return Math.floor(s / 60) + "min";
  if (s < 86400) return Math.floor(s / 3600) + "h";
  if (s < 86400 * 30) return Math.floor(s / 86400) + "d";
  return Math.floor(s / 86400 / 30) + "mes";
}

// as conversas ficam agrupadas pela pasta de trabalho (o "projeto")
function renderSessionList() {
  const list = $("#session-list");
  list.innerHTML = "";
  let dir = null;
  const groups = new Map();
  for (const s of state.sessions) groups.set(s.workdir, [...(groups.get(s.workdir) || []), s]);
  for (const s of [...groups.values()].flat()) {
    if (s.workdir !== dir) {
      dir = s.workdir;
      const head = document.createElement("div");
      head.className = "proj";
      head.title = dir;
      head.innerHTML = `${ICONS.folder}<span class="n">${esc(baseName(dir))}</span><button class="icon add" title="Nova conversa nesta pasta">${ICONS.plus}</button>`;
      const where = dir;
      $(".add", head).onclick = () => newSession(where);
      list.appendChild(head);
    }
    const el = document.createElement("div");
    el.className = "sess" + (state.current && s.id === state.current.id ? " active" : "");
    el.title = s.title || "";
    el.innerHTML = `${s.running ? '<span class="dot"></span>' : ""}<span class="t">${esc(s.title || "Nova conversa")}</span>
      <span class="when">${ago(s.updated)}</span><button class="del" title="Apagar">✕</button>`;
    el.onclick = () => openSession(s.id);
    $(".del", el).onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`Apagar a conversa "${s.title}"?`)) return;
      await api(`/api/sessions/${s.id}`, { method: "DELETE" });
      if (state.current && state.current.id === s.id) { state.current = null; closeStream(); }
      await loadSessions();
      if (!state.current) state.sessions.length ? openSession(state.sessions[0].id) : newSession();
    };
    list.appendChild(el);
  }
}

async function newSession(workdir) {
  const cur = state.current;
  if (cur && !cur.messages.length && (!workdir || workdir === cur.workdir)) { $("#input").focus(); return; }  // já há uma vazia aberta
  const s = await api("/api/sessions", { body: workdir ? { workdir } : {} });
  await loadSessions();
  await openSession(s.id);
  $("#input").focus();
}

function closeStream() {
  if (state.es) { state.es.close(); state.es = null; }
}

async function openSession(id) {
  closeStream();
  localStorage.setItem("harness.session", id);
  $("#sidebar").classList.remove("show");
  state.es = new EventSource(`/api/sessions/${id}/events`);
  state.es.onmessage = (e) => handleEvent(JSON.parse(e.data));
  state.es.onerror = () => { $("#status-text").textContent = "reconectando…"; };
}

// ------------------------------------------------------------ renderização
function renderSnapshot(snap) {
  const s = snap.session;
  state.current = s;
  state.cards.clear();
  state.live = null;
  $("#messages").innerHTML = "";
  $("#session-title").textContent = s.title || "Nova conversa";
  renderWorkdir();
  s.messages.forEach((m, i) => {
    if (s.summary && i === s.summary.at) renderCompacted(s.summary);
    renderMessage(m, i);
  });
  if (s.summary && s.summary.at >= s.messages.length) renderCompacted(s.summary);
  renderTodos(s.todos || []);
  renderUsage(s.usage);
  const live = snap.live;
  if (live.partial) {
    startLive();
    state.liveText = { content: live.partial.content || "", thinking: live.partial.thinking || "" };
    updateLive();
  }
  for (const [cid, out] of Object.entries(live.outputs || {})) appendToolOutput(cid, out);
  for (const ap of Object.values(live.approvals || {})) renderApproval(ap);
  setRunning(live.running, live.status);
  renderSessionList();
  updateEmpty();
  scrollBottom(true);
}

function renderWorkdir() {
  const dir = state.current ? state.current.workdir : "";
  $("#workdir-chip .v").textContent = baseName(dir);
  $("#workdir-chip").title = `Pasta de trabalho: ${dir}\nClique para trocar`;
}

function updateEmpty() {
  const empty = !(state.current && state.current.messages.length) && !state.live;
  $("#empty").classList.toggle("hidden", !empty);
  $("#main").classList.toggle("is-empty", empty);
}

function imgUrl(path) {
  return `/api/sessions/${state.current.id}/files/${path.split(/[\\/]/).map(encodeURIComponent).join("/")}`;
}

function imagesHtml(paths, cls = "msg-images") {
  if (!paths || !paths.length) return "";
  return `<div class="${cls}">` + paths.map((p) => `<img src="${imgUrl(p)}" alt="" loading="lazy">`).join("") + "</div>";
}

function renderMessage(m, index) {
  const box = $("#messages");
  if (m.role === "user" && m._auto) {
    const el = document.createElement("div");
    el.className = "auto-continue";
    el.title = m.content;
    el.textContent = `↻ Harness: ${m._auto}`;
    box.appendChild(el);
    return;
  }
  if (m.role === "user") {
    const el = document.createElement("div");
    el.className = "msg user";
    el.innerHTML = imagesHtml(m._images) + (m.content ? `<div class="bubble">${esc(m.content)}</div>` : "") +
      `<div class="msg-actions"><button data-act="edit" title="Editar e reenviar a partir daqui">editar</button></div>`;
    $("[data-act=edit]", el).onclick = () => editFrom(index ?? state.current.messages.indexOf(m), m);
    box.appendChild(el);
  } else if (m.role === "assistant") {
    const el = document.createElement("div");
    el.className = "msg assistant";
    if (m._thinking) el.appendChild(thinkingEl(m._thinking, false));
    if (m.content && m.content.trim()) {
      const md = document.createElement("div");
      md.className = "md";
      md.innerHTML = MD.render(m.content);
      el.appendChild(md);
    }
    for (const c of m.tool_calls || []) el.appendChild(toolCard(c));
    if (el.childNodes.length) box.appendChild(el);
  } else if (m.role === "tool") {
    fillToolResult(m);
  }
}

function renderCompacted(summary, info) {
  const d = document.createElement("details");
  d.className = "compacted";
  const stats = info && info.before ? ` · ~${(info.before / 1000).toFixed(1)}k → ~${(info.after / 1000).toFixed(1)}k tokens` : "";
  d.innerHTML = `<summary><span>Conversa resumida para caber no contexto${stats}</span><em>ver resumo</em></summary>
    <div class="md"></div><div class="compact-note">O modelo agora vê este resumo no lugar das mensagens acima; elas continuam aqui só para você.</div>`;
  $(".md", d).innerHTML = MD.render(summary.text);
  $("#messages").appendChild(d);
}

function thinkingEl(text, open) {
  const d = document.createElement("details");
  d.className = "thinking";
  d.open = open;
  d.innerHTML = `<summary>${open ? "Pensando…" : "Pensamento"}</summary><div class="think-body"></div>`;
  $(".think-body", d).textContent = text;
  return d;
}

function summarize(name, a) {
  a = a || {};
  switch (name) {
    case "bash": return (a.background ? "[bg] " : "") + (a.command || "");
    case "read_file": case "write_file": case "edit_file": return a.path || "";
    case "list_dir": return a.path || ".";
    case "glob": return a.pattern || "";
    case "grep": return `/${a.pattern || ""}/ ${a.path || ""}`;
    case "view_image": return a.path || a.url || "";
    case "browser_screenshot": case "web_fetch": return a.url || "";
    case "web_search": return a.query || "";
    case "todo_write": return `${(a.todos || []).length} tarefa(s)`;
    case "process_output": case "process_kill": return a.id || "";
    default: return JSON.stringify(a);
  }
}

function argsHtml(name, a) {
  a = a || {};
  if (name === "bash") return `<pre class="args">$ ${esc(a.command || "")}</pre>`;
  if (name === "write_file") return "";
  if (name === "edit_file") return "";
  if (name === "todo_write") return "";
  const keys = Object.keys(a);
  if (!keys.length) return "";
  return `<pre class="args">${esc(JSON.stringify(a, null, 2))}</pre>`;
}

function diffHtml(diff) {
  if (!diff) return "";
  const lines = diff.split("\n").map((l) => {
    let c = "";
    if (l.startsWith("+++") || l.startsWith("---")) c = "hunk";
    else if (l.startsWith("+")) c = "add";
    else if (l.startsWith("-")) c = "del";
    else if (l.startsWith("@@")) c = "hunk";
    return `<span class="${c}">${esc(l) || " "}</span>`;
  });
  return `<pre class="diff">${lines.join("")}</pre>`;
}

function toolCard(call) {
  const name = call.function.name;
  const args = call.function.arguments;
  const el = document.createElement("div");
  el.className = "tool running";
  el.dataset.callId = call.id;
  el.innerHTML = `<div class="tool-head">${ICONS[TOOL_ICONS[name]] || ICONS.terminal}<span class="tool-name">${esc(name)}</span>
    <span class="tool-sum">${esc(summarize(name, args))}</span><span class="tool-state">na fila</span></div>
    <div class="tool-body">${argsHtml(name, args)}<pre class="out hidden"></pre></div>`;
  $(".tool-head", el).onclick = () => el.classList.toggle("open");
  if (name === "bash") el.classList.add("open");
  state.cards.set(call.id, el);
  return el;
}

function setCardState(el, cls, label) {
  el.classList.remove("running", "ok", "err", "waiting");
  el.classList.add(cls);
  $(".tool-state", el).textContent = label;
}

function appendToolOutput(callId, text) {
  const el = state.cards.get(callId);
  if (!el) return;
  const out = $("pre.out", el);
  out.classList.remove("hidden");
  out.textContent = (out.textContent + text).slice(-40000);
  out.scrollTop = out.scrollHeight;
  setCardState(el, "running", "rodando…");
}

function fillToolResult(m) {
  const el = state.cards.get(m.tool_call_id);
  if (!el) return;
  const out = $("pre.out", el);
  const body = $(".tool-body", el);
  $(".approval", el)?.remove();
  setCardState(el, m._error ? "err" : "ok", m._error ? "erro" : "ok");
  if (m.tool_name === "todo_write" && !m._error) { out.classList.add("hidden"); return; }
  if (m._diff) {
    out.insertAdjacentHTML("beforebegin", diffHtml(m._diff));
    if (!m._error) out.classList.add("hidden");
    $(".tool-sum", el).insertAdjacentText("beforeend", diffStat(m._diff));
  }
  const broken = !m._error && /ERRO DE SINTAXE/.test(m.content);  // a edição entrou, mas o arquivo ficou inválido
  if (!m._diff || m._error || broken) {
    out.classList.remove("hidden");
    out.textContent = m.content;
  }
  if (broken) { setCardState(el, "err", "erro de sintaxe"); el.classList.add("open"); }
  if (m._images && m._images.length) {
    body.insertAdjacentHTML("beforeend", imagesHtml(m._images, "tool-images"));
    el.classList.add("open");
  }
  if (m._error) el.classList.add("open");
  if (m.tool_name === "bash" && !m._error && m.content.length < 3000) el.classList.add("open");
  else if (m.tool_name === "bash" && !m._error) el.classList.remove("open");
}

function diffStat(diff) {
  let a = 0, d = 0;
  for (const l of diff.split("\n")) {
    if (l.startsWith("+") && !l.startsWith("+++")) a++;
    else if (l.startsWith("-") && !l.startsWith("---")) d++;
  }
  return `  +${a} −${d}`;
}

function renderApproval(ap) {
  const el = state.cards.get(ap.call_id);
  if (!el) return;
  setCardState(el, "waiting", "aguardando aprovação");
  el.classList.add("open");
  $(".approval", el)?.remove();
  const kindQ = { exec: "Rodar este comando?", edit: "Alterar este arquivo?", net: "Acessar a internet?" }[ap.kind] || "Permitir?";
  const box = document.createElement("div");
  box.className = "approval";
  box.innerHTML = `<div class="q">${kindQ}</div>
    ${ap.dangerous ? '<div class="danger-note">⚠ Este comando parece perigoso (apaga dados, usa sudo, force push…). Confira com atenção.</div>' : ""}
    ${diffHtml(ap.preview)}
    ${ap.name === "write_file" && !ap.preview ? `<pre class="out">${esc((ap.args.content || "").slice(0, 20000))}</pre>` : ""}
    <div class="btns">
      <button class="primary" data-d="allow">Permitir <span class="kbd">Enter</span></button>
      <button data-d="always">Sempre permitir ${esc(ap.name)} nesta conversa</button>
      <input placeholder="ou diga ao agente o que fazer em vez disso…">
      <button class="danger" data-d="deny">Negar</button>
    </div>`;
  el.appendChild(box);
  const input = $("input", box);
  const send = async (decision) => {
    $$("button", box).forEach((b) => (b.disabled = true));
    try {
      await api(`/api/sessions/${state.current.id}/approve`, {
        body: { approval_id: ap.approval_id, decision, feedback: input.value.trim() } });
    } catch (e) { toast(e.message); }
  };
  $$("button[data-d]", box).forEach((b) => (b.onclick = () => send(b.dataset.d)));
  input.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); send("deny"); } };
  box.dataset.approvalId = ap.approval_id;
  scrollBottom();
  $("button.primary", box).focus();
}

function startLive() {
  const el = document.createElement("div");
  el.className = "msg assistant live";
  $("#messages").appendChild(el);
  state.live = el;
  state.liveText = { content: "", thinking: "" };
  updateEmpty();
}

let liveRaf = 0;
function updateLive() {
  if (liveRaf) return;
  liveRaf = requestAnimationFrame(() => {
    liveRaf = 0;
    const el = state.live;
    if (!el) return;
    const { content, thinking } = state.liveText;
    let th = $("details.thinking", el);
    if (thinking && !th) { th = thinkingEl("", true); el.prepend(th); }
    if (th) {
      const body = $(".think-body", th);
      body.textContent = thinking;
      body.scrollTop = body.scrollHeight;
      if (content) { th.open = false; $("summary", th).textContent = "Pensamento"; }
    }
    let md = $(".md", el);
    if (content && !md) { md = document.createElement("div"); md.className = "md cursor"; el.appendChild(md); }
    if (md) md.innerHTML = MD.render(content);
    scrollBottom();
  });
}

function renderTodos(todos) {
  const box = $("#todos");
  box.classList.toggle("hidden", !todos.length);
  const marks = { pending: "○", in_progress: "◐", completed: "●" };
  $("ul", box).innerHTML = todos.map((t) => `<li class="${t.status}"><span>${marks[t.status]}</span><span>${esc(t.content)}</span></li>`).join("");
  const done = todos.filter((t) => t.status === "completed").length;
  $(".todos-head", box).textContent = `Tarefas ${done}/${todos.length}`;
}

function renderUsage(u) {
  const el = $("#usage");
  $("#compact-btn").disabled = !(state.current && state.current.messages.length);
  if (!u || !u.num_ctx) { el.innerHTML = ""; return; }
  const pct = Math.min(100, Math.round((u.context / u.num_ctx) * 100));
  const color = pct > 85 ? "var(--err)" : pct > 65 ? "var(--warn)" : "var(--ok)";
  el.innerHTML = `contexto ${u.estimated ? "~" : ""}${(u.context / 1000).toFixed(1)}k/${Math.round(u.num_ctx / 1000)}k<span class="bar"><i style="width:${pct}%;background:${color}"></i></span>` +
    (u.tok_per_s ? `${u.tok_per_s} tok/s` : "");
  const s = state.info.settings;
  el.title = (u.estimated ? "estimativa depois de compactar; o número exato vem na próxima resposta do modelo"
    : `prompt: ${u.prompt_tokens} tokens · resposta: ${u.output_tokens} tokens`) + (u.ttft ? ` · 1º token em ${u.ttft}s` : "") +
    (s.auto_compact ? `\nresumo automático em ${s.compact_at}% do contexto` : "\nresumo automático desligado");
}

async function compactNow() {
  if (!state.current) return;
  try {
    const r = await api(`/api/sessions/${state.current.id}/compact`, { body: {} });
    toast(r.queued ? "Vai compactar antes do próximo passo do agente." : "Compactando a conversa…");
  } catch (e) { toast(e.message); }
}

function setRunning(running, text) {
  state.running = running;
  $("#send").classList.toggle("hidden", running);
  $("#stop").classList.toggle("hidden", !running);
  const st = $("#status-text");
  st.textContent = running ? (text || "trabalhando…") : "";
  st.classList.toggle("busy", running);
  if (state.current) renderUsage(state.current.usage);
  const s = state.sessions.find((x) => state.current && x.id === state.current.id);
  if (s && s.running !== running) { s.running = running; renderSessionList(); }
}

function notice(text, soft = false) {
  const el = document.createElement("div");
  el.className = "notice" + (soft ? " soft" : "");
  el.textContent = text;
  $("#messages").appendChild(el);
  scrollBottom();
}

let stick = true;
$("#messages-wrap").addEventListener("scroll", (e) => {
  const w = e.target;
  stick = w.scrollHeight - w.scrollTop - w.clientHeight < 120;
});
function scrollBottom(force) {
  const w = $("#messages-wrap");
  if (force || stick) w.scrollTop = w.scrollHeight;
}

// ------------------------------------------------------------ eventos do servidor
function handleEvent(ev) {
  switch (ev.type) {
    case "snapshot": renderSnapshot(ev); break;
    case "status": setRunning(ev.running, ev.text); break;
    case "assistant_start": startLive(); break;
    case "delta":
      if (!state.live) startLive();
      state.liveText[ev.field] += ev.text;
      updateLive();
      break;
    case "message": {
      const m = ev.message;
      if (m.role === "assistant") { state.live?.remove(); state.live = null; }
      if (m._discard) break;
      state.current.messages.push(m);
      renderMessage(m, state.current.messages.length - 1);
      updateEmpty();
      scrollBottom();
      break;
    }
    case "tool_start": {
      const el = state.cards.get(ev.call_id);
      if (el) setCardState(el, "running", "rodando…");
      break;
    }
    case "tool_output": appendToolOutput(ev.call_id, ev.text); scrollBottom(); break;
    case "approval": renderApproval(ev); notifyApproval(ev); break;
    case "approval_resolved": {
      const box = $(`.approval[data-approval-id="${ev.approval_id}"]`);
      if (box) {
        const card = box.closest(".tool");
        box.remove();
        if (card) setCardState(card, ev.decision === "deny" ? "err" : "running", ev.decision === "deny" ? "negado" : "rodando…");
      }
      break;
    }
    case "todos": state.current.todos = ev.todos; renderTodos(ev.todos); break;
    case "usage": state.current.usage = ev.usage; renderUsage(ev.usage); break;
    case "compacted":
      state.current.summary = ev.summary;
      renderCompacted(ev.summary, ev);
      scrollBottom();
      break;
    case "title":
      $("#session-title").textContent = ev.title;
      loadSessions();
      break;
    case "session":
      Object.assign(state.current, ev.session);
      $("#session-title").textContent = state.current.title;
      renderWorkdir();
      loadSessions();
      break;
    case "error": notice(ev.text, ev.text === "interrompido."); break;
    case "done":
      state.live?.remove(); state.live = null;
      setRunning(false);
      $$(".tool.running").forEach((el) => setCardState(el, "err", "interrompido"));
      $$(".tool.waiting").forEach((el) => setCardState(el, "err", "cancelado"));
      $$(".approval").forEach((el) => el.remove());
      if (document.hidden) notify("Harness", "O agente terminou.");
      break;
  }
}

function notify(title, body) {
  if (!("Notification" in window)) return;
  if (Notification.permission === "granted") new Notification(title, { body });
}
function notifyApproval(ev) {
  if (document.hidden) notify("Harness precisa de aprovação", `${ev.name}: ${summarize(ev.name, ev.args).slice(0, 120)}`);
}

// ------------------------------------------------------------ envio
async function send(textOverride) {
  if (!state.current) return;
  const input = $("#input");
  const text = textOverride ?? input.value.trim();
  if (/^\/(compact|compactar|resumir)$/i.test(text)) {
    input.value = "";
    autoGrow();
    compactNow();
    return;
  }
  if (!text && !state.attachments.length) return;
  if (state.running) { toast("O agente ainda está trabalhando. Pare-o ou espere (Compactar funciona mesmo assim)."); return; }
  if ("Notification" in window && Notification.permission === "default") Notification.requestPermission();
  const images = state.attachments.slice();
  input.value = "";
  autoGrow();
  state.attachments = [];
  renderAttachments();
  setRunning(true, "enviando…");
  try {
    await api(`/api/sessions/${state.current.id}/message`, { body: { text, images } });
  } catch (e) {
    setRunning(false);
    input.value = text;
    state.attachments = images;
    renderAttachments();
    toast(e.message, 6000);
  }
}

async function editFrom(index, m) {
  if (state.running) { toast("Pare o agente antes de editar."); return; }
  const text = prompt("Editar mensagem (as respostas seguintes serão apagadas):", m.content);
  if (text === null) return;
  await api(`/api/sessions/${state.current.id}/truncate`, { body: { index } });
  await openSession(state.current.id);
  setTimeout(() => send(text), 300);
}

function autoGrow() {
  const t = $("#input");
  t.style.height = "auto";
  t.style.height = Math.min(t.scrollHeight, 260) + "px";
}

function addFiles(files) {
  for (const f of files) {
    if (!f.type.startsWith("image/")) continue;
    const r = new FileReader();
    r.onload = () => { state.attachments.push(r.result); renderAttachments(); };
    r.readAsDataURL(f);
  }
}

function renderAttachments() {
  const box = $("#attachments");
  box.innerHTML = "";
  state.attachments.forEach((src, i) => {
    const d = document.createElement("div");
    d.className = "att";
    d.innerHTML = `<img src="${src}" alt=""><button title="Remover">✕</button>`;
    $("button", d).onclick = () => { state.attachments.splice(i, 1); renderAttachments(); };
    box.appendChild(d);
  });
}

// ------------------------------------------------------------ seletor de pasta
let folderCb = null;
const folder = { path: "", parent: null, dirs: [], roots: [] };  // pasta aberta no seletor
const sepOf = (p) => (p.includes("\\") ? "\\" : "/");
const joinPath = (base, name) => base.replace(/[\\/]+$/, "") + sepOf(base) + name;

async function pickFolder(start, cb) {
  folderCb = cb;
  $("#modal-folder").classList.remove("hidden");
  await browse(start || state.info.home);
  $("#folder-filter").focus();
}

async function browse(path) {
  try {
    Object.assign(folder, await api(`/api/fs?path=${encodeURIComponent(path)}`));
  } catch (e) { toast(e.message); return; }
  $("#folder-filter").value = "";
  showPathInput(false);
  renderCrumbs();
  renderPlaces();
  renderFolders();
}

function rowButton(icon, label, onclick, extra = "") {
  const b = document.createElement("button");
  b.type = "button";
  b.innerHTML = `${ICONS[icon]}<span class="n">${esc(label)}</span>${extra}`;
  b.onclick = onclick;
  return b;
}

// caminho em pedaços clicáveis: / › home › você › projeto
function renderCrumbs() {
  const box = $("#folder-crumbs");
  box.innerHTML = "";
  const sep = sepOf(folder.path);
  const parts = folder.path.split(/[\\/]+/).filter(Boolean);
  const add = (label, target, last) => {
    if (box.children.length) box.insertAdjacentHTML("beforeend", `<span>${ICONS["chev-right"]}</span>`);
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.className = last ? "on" : "";
    b.onclick = () => browse(target);
    box.appendChild(b);
  };
  let acc = sep === "/" ? "" : null;  // no Windows o primeiro pedaço é a unidade (C:)
  if (sep === "/") add("/", "/", !parts.length);
  parts.forEach((part, i) => {
    acc = acc === null ? part + sep : acc.endsWith(sep) ? acc + part : acc + sep + part;
    add(part, acc, i === parts.length - 1);
  });
  box.scrollLeft = box.scrollWidth;
}

function renderPlaces() {
  const box = $("#folder-places");
  box.innerHTML = "";
  const seen = new Set();
  const head = (text) => box.insertAdjacentHTML("beforeend", `<div class="plabel">${text}</div>`);
  const add = (label, path, icon) => {
    if (!path || seen.has(path)) return;
    seen.add(path);
    const b = rowButton(icon, label, () => browse(path));
    b.title = path;
    b.classList.toggle("on", path === folder.path);
    box.appendChild(b);
  };
  head("Atalhos");
  add("Início", state.info.home, "home");
  for (const root of folder.roots || []) add(root, root, "folder");
  const recent = [...new Set(state.sessions.map((s) => s.workdir))].filter((p) => p && p !== state.info.home).slice(0, 8);
  if (recent.length) head("Projetos");
  for (const p of recent) add(baseName(p), p, "folder");
}

function renderFolders() {
  const list = $("#folder-list");
  list.innerHTML = "";
  const q = $("#folder-filter").value.trim().toLowerCase();
  const dirs = folder.dirs.filter((d) => d.toLowerCase().includes(q));
  for (const d of dirs)
    list.appendChild(rowButton("folder", d, () => browse(joinPath(folder.path, d)), `<span class="go">${ICONS["chev-right"]}</span>`));
  if (!dirs.length)
    list.innerHTML = `<div class="none">${folder.dirs.length ? "Nenhuma pasta com esse nome." : "Esta pasta não tem subpastas."}</div>`;
  $("#folder-up").disabled = !folder.parent;
  $("#folder-choose").textContent = `Usar “${baseName(folder.path) || folder.path}”`;
}

function showPathInput(show) {
  $("#folder-crumbs").classList.toggle("hidden", show);
  const input = $("#folder-path");
  input.classList.toggle("hidden", !show);
  input.value = folder.path;
  if (show) { input.focus(); input.select(); }
}

$("#folder-up").onclick = () => folder.parent && browse(folder.parent);
$("#folder-edit").onclick = () => showPathInput($("#folder-path").classList.contains("hidden"));
$("#folder-path").onkeydown = (e) => { if (e.key === "Enter") browse(e.target.value); };
$("#folder-filter").oninput = renderFolders;
$("#folder-filter").onkeydown = (e) => {
  const only = $$("#folder-list button");
  if (e.key === "Enter" && only.length === 1) only[0].click();  // sobrou uma pasta no filtro: Enter entra nela
};
$("#folder-mkdir").onclick = async () => {
  const name = $("#folder-new").value.trim();
  if (!name) return;
  try {
    const r = await api("/api/fs/mkdir", { body: { path: joinPath(folder.path, name) } });
    $("#folder-new").value = "";
    browse(r.path);
  } catch (e) { toast(e.message); }
};
$("#folder-new").onkeydown = (e) => { if (e.key === "Enter") $("#folder-mkdir").click(); };
$("#folder-choose").onclick = () => {
  $("#modal-folder").classList.add("hidden");
  folderCb && folderCb(folder.path);
};

// ------------------------------------------------------------ configurações
function openSettings() {
  const f = $("#settings-form");
  const s = state.info.settings;
  fillModelSelect(f.model, s.model);
  for (const el of f.elements) {
    if (!el.name || el.name === "model") continue;
    if (el.type === "checkbox") el.checked = !!s[el.name];
    else el.value = s[el.name] ?? "";
  }
  updateCtxHint();
  showBackendFields();
  const info = [];
  info.push(state.info.ollama_error ? `⚠ ${state.info.ollama_error}` : `${state.info.ollama} conectado.`);
  info.push(state.info.playwright ? "Playwright instalado: browser_screenshot disponível." :
    "Playwright não instalado: sem browser_screenshot (veja o README para ativar).");
  $("#settings-info").innerHTML = info.map(esc).join("<br>");
  $("#modal-settings").classList.remove("hidden");
}
function showBackendFields() {
  const b = $("#settings-form").backend.value;
  $$("#settings-form [data-backend]").forEach((el) => el.classList.toggle("hidden", el.dataset.backend !== b));
}
function modelInfo(name) {
  return (state.info.models || []).find((m) => m.name === name);
}
function updateCtxHint() {
  const f = $("#settings-form");
  const m = modelInfo(f.model.value);
  const hint = $("#ctx-hint");
  const max = m && m.context_length;
  f.num_ctx.max = max || "";
  if (max) {
    const over = +f.num_ctx.value > max;
    hint.innerHTML = `Máximo deste modelo: <b>${max.toLocaleString("pt-BR")}</b> tokens. ` +
      `<button type="button" class="link" id="ctx-max">usar o máximo</button>` +
      (over ? `<br><span class="warn">Acima do máximo: será usado ${max.toLocaleString("pt-BR")}.</span>` : "") +
      (state.info.settings.backend === "openai" ? `<br>No llama-server o contexto é o do <code>-c</code> com que ele foi iniciado.`
        : `<br>Mais contexto ocupa mais memória (VRAM/RAM); se não couber, o Ollama joga parte para a CPU e fica lento.`);
    $("#ctx-max").onclick = () => { f.num_ctx.value = max; updateCtxHint(); };
  } else {
    hint.textContent = m ? "O Ollama não informou o máximo deste modelo. Mais contexto ocupa mais memória de vídeo."
      : "Modelo não encontrado na lista do Ollama. Mais contexto ocupa mais memória de vídeo.";
  }
}

$("#save-settings").onclick = async () => {
  const f = $("#settings-form");
  const changes = {};
  for (const el of f.elements) {
    if (!el.name) continue;
    changes[el.name] = el.type === "checkbox" ? el.checked : el.value;
  }
  try {
    await saveSettings(changes);
    $("#modal-settings").classList.add("hidden");
    await loadState();
    toast("Configurações salvas. Valem a partir da próxima mensagem.");
  } catch (e) { toast(e.message, 6000); }
};
$("#settings-form").model.addEventListener("change", updateCtxHint);
$("#settings-form").backend.addEventListener("change", showBackendFields);
$("#settings-form").num_ctx.addEventListener("input", updateCtxHint);
$$("[data-pick]").forEach((b) => (b.onclick = () => {
  const input = $(`[name=${b.dataset.pick}]`);
  pickFolder(input.value, (p) => (input.value = p));
}));

// ------------------------------------------------------------ ligações
$("#send").onclick = () => send();
$("#stop").onclick = () => state.current && api(`/api/sessions/${state.current.id}/stop`, { body: {} }).catch((e) => toast(e.message));
$("#new-session").onclick = () => newSession(state.current && state.current.workdir);
$("#new-project").onclick = () => pickFolder(state.current && state.current.workdir, (p) => newSession(p).catch((e) => toast(e.message)));
$("#compact-btn").onclick = compactNow;
$("#open-settings").onclick = openSettings;
$("#toggle-sidebar").onclick = () => $("#sidebar").classList.toggle("show");
$("#attach").onclick = () => $("#file-input").click();
$("#file-input").onchange = (e) => { addFiles(e.target.files); e.target.value = ""; };
$$(".modal .close").forEach((b) => (b.onclick = () => b.closest(".modal").classList.add("hidden")));
$$(".modal").forEach((m) => m.addEventListener("mousedown", (e) => { if (e.target === m) m.classList.add("hidden"); }));
$("#todos .todos-head").onclick = () => $("#todos").classList.toggle("collapsed");
$$(".suggestions button").forEach((b) => (b.onclick = () => { $("#input").value = b.textContent; autoGrow(); $("#input").focus(); }));

const input = $("#input");
input.addEventListener("input", autoGrow);
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
});
input.addEventListener("paste", (e) => {
  const files = [...(e.clipboardData?.files || [])];
  if (files.some((f) => f.type.startsWith("image/"))) { e.preventDefault(); addFiles(files); }
});
const box = $(".composer-box");
document.addEventListener("dragover", (e) => { e.preventDefault(); box.classList.add("drag"); });
document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) box.classList.remove("drag"); });
document.addEventListener("drop", (e) => { e.preventDefault(); box.classList.remove("drag"); addFiles(e.dataTransfer.files); });

$("#model-btn").onclick = (e) => {
  if (state.info.settings.backend === "local") { openModels(); return; }
  const models = state.info.models || [];
  if (!models.length) { toast("Nenhum modelo instalado no Ollama. Rode: ollama pull <modelo>"); return; }
  const hint = (m) => {
    const caps = m.capabilities || [];
    return [m.parameter_size, m.context_length && `${Math.round(m.context_length / 1024)}k de contexto`,
      caps.includes("vision") && "visão", caps.includes("thinking") && "raciocínio",
      m.capabilities && !caps.includes("tools") && "sem tools"].filter(Boolean).join(" · ");
  };
  openMenu(e.currentTarget, models.map((m) => ({ value: m.name, label: m.name, hint: hint(m), on: m.name === state.info.settings.model })),
    async (model) => {
      try { await saveSettings({ model }); renderChips(); toast(`Modelo: ${model}`); } catch (err) { toast(err.message); }
    });
};
$("#mode-btn").onclick = (e) => {
  openMenu(e.currentTarget, MODES.map(([value, label, hint]) => ({ value, label, hint, on: value === state.info.settings.mode })),
    async (mode) => {
      try {
        await saveSettings({ mode });
        renderChips();
        toast(`Modo: ${MODE_NAMES[mode]}` + (state.running ? " (vale a partir da próxima ação)" : ""));
      } catch (err) { toast(err.message); }
    });
};
$("#workdir-chip").onclick = () => {
  if (!state.current) return;
  pickFolder(state.current.workdir, async (p) => {
    try { await api(`/api/sessions/${state.current.id}`, { method: "PATCH", body: { workdir: p } }); }
    catch (e) { toast(e.message); }
  });
};
$("#session-title").ondblclick = (e) => {
  const el = e.target;
  el.contentEditable = "true";
  el.focus();
  document.getSelection().selectAllChildren(el);
  const finish = async () => {
    el.contentEditable = "false";
    const title = el.textContent.trim();
    if (title && state.current && title !== state.current.title)
      await api(`/api/sessions/${state.current.id}`, { method: "PATCH", body: { title } }).catch((er) => toast(er.message));
  };
  el.onblur = finish;
  el.onkeydown = (k) => { if (k.key === "Enter") { k.preventDefault(); el.blur(); } };
};
document.addEventListener("click", (e) => {
  if (!e.target.closest("#menu, #model-btn, #mode-btn")) closeMenu();
  const img = e.target.closest(".msg-images img, .tool-images img, .md img");
  if (img) { $("#lightbox img").src = img.src; $("#lightbox").classList.remove("hidden"); return; }
  if (e.target.closest("#lightbox")) { $("#lightbox").classList.add("hidden"); return; }
  const copy = e.target.closest(".code .copy");
  if (copy) {
    navigator.clipboard?.writeText($("code", copy.closest(".code")).textContent);
    copy.textContent = "copiado"; setTimeout(() => (copy.textContent = "copiar"), 1200);
  }
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    $$(".modal, #lightbox, #menu").forEach((m) => m.classList.add("hidden"));
    if (state.running && document.activeElement === input) $("#stop").click();
  }
});

// ------------------------------------------------------------ modelos locais (llama.cpp)
const models = { open: false, timer: null, data: null, autoUse: null, expanded: {} };
const num = (n) => (+n).toLocaleString("pt-BR", { maximumFractionDigits: 1 });
const gb = (n) => `${(+n).toLocaleString("pt-BR", { maximumFractionDigits: 1 })} GB`;
const pct = (j) => (j && j.total ? Math.min(100, Math.round((j.done / j.total) * 100)) : 0);

async function openModels() {
  models.open = true;
  $("#modal-models").classList.remove("hidden");
  await refreshModels();
}
function closeModels() {
  models.open = false;
  clearTimeout(models.timer);
}
async function refreshModels(refreshHw = false) {
  clearTimeout(models.timer);
  if (!models.open) return;
  try {
    models.data = await api("/api/local" + (refreshHw ? "?refresh=1" : ""));
  } catch (e) {
    $("#models-body").innerHTML = `<div class="info">⚠ ${esc(e.message)}</div>`;
    return;
  }
  await maybeAutoUse();
  renderModels();
  const busy = Object.values(models.data.jobs).some((j) => j.status === "running") || models.data.server.state === "starting";
  models.timer = setTimeout(refreshModels, busy ? 1000 : 4000);
}

// "Baixar e usar": instala o llama.cpp se faltar, baixa o modelo e passa a usá-lo
async function oneClick(id) {
  try {
    if (!models.data.llamacpp.exe) await api("/api/local/install", { body: {} });
    const row = models.data.models.find((m) => m.id === id);
    if (!row.downloaded) await api("/api/local/download", { body: { id } });
    models.autoUse = id;
    await refreshModels();
  } catch (e) { toast(e.message, 6000); }
}
async function maybeAutoUse() {
  const id = models.autoUse;
  if (!id) return;
  const d = models.data;
  const jobs = [d.jobs["llama.cpp"], d.jobs[id]].filter(Boolean);
  if (jobs.some((j) => j.status === "error" || j.status === "cancelled")) { models.autoUse = null; return; }
  const row = d.models.find((m) => m.id === id);
  if (row && row.downloaded && d.llamacpp.exe) {
    models.autoUse = null;
    await useModel(id, true);
  }
}
async function useModel(id, quiet) {
  try {
    const r = await api("/api/local/use", { body: { id } });
    state.info.settings = r.settings;
    await loadState();
    const row = models.data && models.data.models.find((m) => m.id === id);
    toast(`Pronto: ${row ? row.name : id}. Ele carrega na memória quando você mandar a primeira mensagem.`, quiet ? 6000 : 4000);
    if (models.open) refreshModels();
  } catch (e) { toast(e.message, 6000); }
}
async function modelAction(act, id) {
  try {
    if (act === "use") return useModel(id);
    if (act === "oneclick") return oneClick(id);
    if (act === "delete" && !confirm("Apagar os arquivos deste modelo do disco?")) return;
    if (act === "install") await api("/api/local/install", { body: {} });
    else await api(`/api/local/${act}`, { body: { id } });
    if (act === "delete") await loadState();
    refreshModels();
  } catch (e) { toast(e.message, 6000); }
}

function progressHtml(job, label) {
  const sizes = job.total ? ` · ${gb(job.done / 1e9)} de ${gb(job.total / 1e9)}` : "";
  return `<div class="progress"><div style="width:${pct(job)}%"></div></div>
    <div class="prog-text">${esc(job.status_text || label)} ${pct(job)}%${sizes}</div>`;
}

function renderModels() {
  const d = models.data;
  const cur = state.info.settings.backend === "local" ? state.info.settings.local_model : null;
  const inst = d.jobs["llama.cpp"];
  let llama;
  if (inst && inst.status === "running") llama = progressHtml(inst, "Instalando o llama.cpp…");
  else if (d.llamacpp.exe) llama = `<span class="ok-dot"></span>llama.cpp ${d.llamacpp.tag ? esc(d.llamacpp.tag) : "do sistema"} instalado`;
  else llama = `<span>llama.cpp não instalado.</span> <button class="primary sm" data-act="install">Instalar</button>`;
  if (inst && inst.status === "error") llama += `<div class="err-text">Falhou: ${esc(inst.error)}</div>`;

  const srv = d.server;
  const srvText = { ready: "carregado e pronto", starting: "carregando na memória…", error: "erro ao carregar" }[srv.state];
  const rec = d.models.find((m) => m.recommended);
  let hero = "";
  if (rec && !(rec.downloaded && cur === rec.id)) {
    const job = d.jobs[rec.id];
    const busy = job && job.status === "running";
    hero = `<div class="hero">
      <div class="hero-l"><div class="label">Recomendado para esta máquina</div>
        <div class="hero-name">${esc(rec.name)}</div>
        <div class="hero-sub">${[rec.note, `~${num(rec.speed)} tokens/s`, gb(rec.size_gb)].filter(Boolean).map(esc).join(" · ")}</div></div>
      ${busy ? `<div class="hero-r">${progressHtml(job, "Baixando…")}</div>`
        : `<button class="primary" data-act="${rec.downloaded ? "use" : "oneclick"}" data-id="${rec.id}">
            ${rec.downloaded ? "Usar" : d.llamacpp.exe ? "Baixar e usar" : "Instalar e usar"}</button>`}
    </div>`;
  } else if (!rec) {
    hero = `<div class="info">Nenhum modelo do catálogo cabe bem nesta máquina com ${state.info.settings.num_ctx.toLocaleString("pt-BR")} tokens de contexto. Diminua a janela de contexto em Configurações ou use um servidor de outra máquina.</div>`;
  }

  const row = (m) => {
    const job = d.jobs[m.id];
    const running = job && job.status === "running";
    const badges = [
      m.recommended && `<span class="badge acc">recomendado</span>`,
      cur === m.id && `<span class="badge ok">em uso${srvText ? " · " + srvText : ""}</span>`,
      m.downloaded && cur !== m.id && `<span class="badge">baixado</span>`,
      m.active_b < m.params_b && `<span class="badge">MoE · ${m.active_b}B ativos</span>`,
      m.vision && `<span class="badge">visão</span>`,
    ].filter(Boolean).join("");
    const verdictCls = { 0: "good", 1: "slow", 2: "bad", 3: "bad" }[m.tier];
    const gpuPart = d.hardware.unified_memory || !d.hardware.vram_gb ? "" : ` · ${m.gpu_percent}% na GPU`;
    const speed = m.fits ? `~${num(m.speed)} tokens/s${gpuPart}` : `precisa de ~${gb(m.need_gb)} de memória`;
    let actions;
    if (running) actions = `<button class="ghost sm" data-act="cancel" data-id="${m.id}">Cancelar</button>`;
    else if (m.downloaded) actions = (cur === m.id ? "" : `<button class="primary sm" data-act="use" data-id="${m.id}">Usar</button>`) +
      `<button class="ghost sm" data-act="delete" data-id="${m.id}" title="Apagar do disco">Apagar</button>`;
    else actions = `<button class="ghost sm" data-act="download" data-id="${m.id}" ${m.disk_ok ? "" : "disabled title='Sem espaço em disco'"}>Baixar · ${gb(m.size_gb)}</button>`;
    const err = job && job.status === "error" ? `<div class="err-text">${esc(job.error)}</div>` : "";
    return `<div class="mrow ${cur === m.id ? "current" : ""}">
      <div class="mrow-main">
        <div class="mrow-title"><span class="mname">${esc(m.name)}</span>${badges}</div>
        <div class="mrow-sub"><span class="verdict ${verdictCls}">${esc(m.verdict)}</span> · ${speed} · nota ${m.quality}${m.note ? " · " + esc(m.note) : ""}</div>
        ${running ? progressHtml(job, "Baixando…") : ""}${err}
      </div>
      <div class="mrow-act">${actions}</div>
    </div>`;
  };
  const fit = d.models.filter((m) => m.fits);
  const nofit = d.models.filter((m) => !m.fits);
  const srvErr = srv.state === "error" && srv.error ? `<details class="err-box" data-key="log" ${models.expanded.log ? "open" : ""}><summary>O llama-server não carregou o modelo (ver log)</summary><pre>${esc(srv.error)}</pre></details>` : "";
  const body = $("#models-body");
  const scroll = body.scrollTop;
  body.innerHTML = `
    <div class="hw"><div><div class="label">Sua máquina</div><div class="hw-text">${esc(d.hardware_text)}</div></div>
      <button class="link" data-act="rescan">detectar de novo</button></div>
    <div class="llama">${llama}</div>
    ${hero}${srvErr}
    <div class="label">Modelos que cabem (o melhor para esta máquina primeiro)</div>
    <div class="mlist">${fit.map(row).join("") || `<div class="info">Nenhum.</div>`}</div>
    ${nofit.length ? `<details class="nofit" data-key="nofit" ${models.expanded.nofit ? "open" : ""}><summary>Não cabem nesta máquina (${nofit.length})</summary><div class="mlist">${nofit.map(row).join("")}</div></details>` : ""}`;
  body.scrollTop = scroll;
  $("#models-foot").textContent = `Arquivos em ${d.models_dir}. Velocidades são estimativas.`;
}

// a tela se redesenha sozinha: lembra o que a pessoa abriu e onde estava rolando
$("#models-body").addEventListener("toggle", (e) => {
  if (e.target.dataset && e.target.dataset.key) models.expanded[e.target.dataset.key] = e.target.open;
}, true);
$("#models-body").addEventListener("click", (e) => {
  const b = e.target.closest("[data-act]");
  if (!b) return;
  if (b.dataset.act === "rescan") { refreshModels(true); return; }
  modelAction(b.dataset.act, b.dataset.id);
});
$$("#modal-models .close").forEach((b) => b.addEventListener("click", closeModels));
$("#modal-models").addEventListener("mousedown", (e) => { if (e.target.id === "modal-models") closeModels(); });
$("#open-models").onclick = openModels;
$("#settings-open-models").onclick = () => { $("#modal-settings").classList.add("hidden"); openModels(); };

// ------------------------------------------------------------ início
(async function init() {
  try {
    await loadState();
  } catch (e) {
    toast("Não consegui falar com o servidor do harness: " + e.message, 8000);
    return;
  }
  await loadSessions();
  const last = localStorage.getItem("harness.session");
  if (last && state.sessions.some((s) => s.id === last)) await openSession(last);
  else if (state.sessions.length) await openSession(state.sessions[0].id);
  else await newSession();
  const st0 = state.info.settings;
  if (st0.backend === "local" && (!st0.local_model || state.info.ollama_error)) setTimeout(openModels, 400);
  else if (st0.backend !== "local" && !st0.model) setTimeout(openSettings, 400);
  setInterval(() => { if (!document.hidden) loadSessions().catch(() => {}); }, 15000);
})();
