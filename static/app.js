"use strict";
const $ = (q, root = document) => root.querySelector(q);
const $$ = (q, root = document) => [...root.querySelectorAll(q)];
const app = $("#app"),
  dialog = $("#dialog");
const esc = (x) =>
  String(x ?? "").replace(
    /[&<>"']/g,
    (s) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[s],
  );
const icon = (name) =>
  `<svg class="icon" aria-hidden="true" width="18" height="18"><use href="/static/icons.svg#${name}"></use></svg>`;
const brand = `<div class="brand"><img src="/static/mark.svg" alt="">SmartoAI</div>`;
const providerNames = { groq: "Groq", gemini: "Gemini", openrouter: "OpenRouter", cloudflare: "Cloudflare" };
const roles = {
  Supervisor: ["brain-circuit", "purple"],
  Planner: ["list-checks", "purple"],
  Research: ["search", "blue"],
  Coding: ["code-xml", "teal"],
  Analysis: ["chart-column", "orange"],
  Writing: ["pen-line", "pink"],
  Reviewer: ["clipboard-check", "teal"],
};
const badge = (role) => {
  const [glyph, shade] = roles[role] instanceof Array ? roles[role] : ["bot", "purple"];
  return `<span class="glyph ${shade}">${icon(glyph, 21)}</span>`;
};
const date = (t) =>
  new Date(t).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const statusTag = (s) => `<span class="status ${esc(s)}">${esc(s)}</span>`;
const busy = (text) => `<span class="busy">${icon("loader-circle", 18)}${text}</span>`;
let state,
  page = "Overview",
  run,
  stream,
  selected,
  tab,
  refreshPromise,
  toastTimer,
  reconnect;
const theme = () => document.documentElement.dataset.theme === "dark";
document.documentElement.dataset.theme = localStorage.getItem("theme") || "light";
const themeButton = () =>
  `<button type="button" class="iconBtn theme" aria-label="Switch to ${theme() ? "light" : "dark"} mode" title="Switch theme">${icon(theme() ? "sun" : "moon", 19)}</button>`;
function notify(message) {
  clearTimeout(toastTimer);
  $("#toast").hidden = false;
  $("#toast").textContent = message;
  toastTimer = setTimeout(() => ($("#toast").hidden = true), 4500);
}
function loading(btn, label = "Saving…") {
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = busy(label);
  return () => {
    btn.disabled = false;
    btn.innerHTML = original;
  };
}
async function api(path, data, method = data ? "POST" : "GET", retry = true) {
  const r = await fetch("/api/" + path, {
    method,
    headers: { "X-Smarto": "1", "Content-Type": "application/json" },
    body: data ? JSON.stringify(data) : undefined,
  });
  if (r.status === 401 && retry && !path.startsWith("auth/")) {
    try {
      refreshPromise ??= api("auth/refresh", {}, "POST", false).finally(() => (refreshPromise = null));
      await refreshPromise;
      return api(path, data, method, false);
    } catch {
      if (state) authPage("login", "Your session ended. Sign in again.");
      throw Object.assign(new Error("Please sign in."), { status: 401 });
    }
  }
  const result = await r.json().catch(() => ({}));
  if (!r.ok)
    throw Object.assign(new Error(result.detail || "Request failed. Please try again."), { status: r.status });
  return result;
}
function stopStream() {
  stream?.close();
  stream = null;
  clearTimeout(reconnect);
}
function buttonEvents(root, actions) {
  $$("[data-act]", root).forEach((b) => {
    if (actions[b.dataset.act])
      b.onclick = async () => {
        try {
          await actions[b.dataset.act](b.dataset.id, b);
        } catch (e) {
          notify(e.message);
        }
      };
  });
}
document.addEventListener("click", (e) => {
  const b = e.target.closest(".theme");
  if (!b) return;
  localStorage.setItem("theme", (document.documentElement.dataset.theme = theme() ? "light" : "dark"));
  b.outerHTML = themeButton();
});
const authModes = {
  login: ["Sign in to SmartoAI", "Access your agents, teams, and saved workflows", "Sign in"],
  signup: ["Create your account", "Set up your SmartoAI workspace", "Create account"],
  recover: ["Reset your password", "Enter your email to receive a password reset link.", "Send reset link"],
  password: ["Choose a new password", "Use at least 8 characters.", "Update password"],
};
function authPage(mode = "login", message = "", success = false) {
  state = null;
  stopStream();
  dialog.close();
  const [title, sub, action] = authModes[mode];
  document.title = action + " · SmartoAI";
  app.innerHTML = `<main class="auth">
    <div class="auth-left">
      <header>${brand}${themeButton()}</header>
      <section class="entry">
        <h1>${title}</h1><p>${sub}</p>
        <form id="authform">
          ${mode === "password" ? "" : `<label>Email address<div class="field">${icon("mail")}<input name="email" type="email" placeholder="you@example.com" autocomplete="email" maxlength="254" required></div></label>`}
          ${mode === "recover" ? "" : `<label>Password<div class="field">${icon("lock-keyhole")}<input name="password" type="password" autocomplete="${mode === "login" ? "current-password" : "new-password"}" placeholder="${mode === "login" ? "Enter your password" : "At least 8 characters"}" minlength="${mode === "login" ? 1 : 8}" maxlength="256" required><button type="button" class="reveal" aria-label="Show password">${icon("eye")}</button></div></label>`}
          ${mode === "login" ? `<div class="spread"><label class="inline"><input name="remember" type="checkbox">Remember me</label><button type="button" class="link" data-mode="recover">Forgot password?</button></div>` : ""}
          <div role="alert" class="feedback ${success ? "success" : ""}">${esc(message)}</div>
          <button class="primary auth-submit">${action}${icon("arrow-right", 19)}</button>
        </form>
        <div class="alternate">${mode === "login" ? "Don’t have an account?" : mode === "signup" ? "Already have an account?" : ""}
        <button class="link" data-mode="${mode === "login" ? "signup" : "login"}">${mode === "login" ? "Sign up" : mode === "signup" ? "Sign in" : "Back to sign in"}</button></div>
      </section>
      <footer><button id="guestBack" type="button">${icon("arrow-left")}Back to guest workspace</button></footer>
    </div>
  </main>`;
  $$(".auth [data-mode]").forEach((b) => (b.onclick = () => authPage(b.dataset.mode)));
  $("#guestBack").onclick = () => guestHome();
  const f = $("#authform");
  if ($(".reveal"))
    $(".reveal").onclick = (e) => {
      const show = f.password.type === "password";
      f.password.type = show ? "text" : "password";
      e.currentTarget.innerHTML = icon(show ? "eye-off" : "eye");
      e.currentTarget.setAttribute("aria-label", show ? "Hide password" : "Show password");
    };
  f.onsubmit = async (e) => {
    e.preventDefault();
    const restore = loading($(".auth-submit"), "Please wait…");
    $(".feedback").textContent = "";
    try {
      const data = Object.fromEntries(new FormData(f));
      if (mode === "login") data.remember = f.remember.checked;
      const r = await api("auth/" + mode, data);
      if (r.confirm || mode === "recover")
        return authPage(
          "login",
          r.confirm
            ? "Check your email to confirm your account."
            : "If the account exists, a reset link is on its way.",
          true,
        );
      await openWorkspace();
    } catch (err) {
      if ($(".feedback")) {
        $(".feedback").classList.remove("success");
        $(".feedback").textContent = err.message;
      }
    } finally {
      restore();
    }
  };
}
async function logout() {
  const data = await api("auth/logout", {});
  await guestHome();
  if (data.local_only) notify("Signed out locally. Supabase could not revoke your session.");
}
async function openWorkspace() {
  try {
    state = await api("workspace");
    navigate("Overview");
  } catch (err) {
    if (err.status === 401) return guestHome();
    app.innerHTML = `<section class="setup">${brand}<h1>Workspace setup</h1><p>${esc(err.message)}</p><div class="row"><button class="primary">Retry connection</button><button class="outline">Sign out</button></div></section>`;
    $(".setup .primary").onclick = openWorkspace;
    $(".setup .outline").onclick = logout;
  }
}
async function init() {
  const hash = new URLSearchParams(location.hash.slice(1));
  if (location.hash) history.replaceState(null, "", location.pathname);
  if (hash.get("error")) return authPage("login", "This email link has expired. Request a new link.");
  if (hash.has("access_token")) {
    try {
      await api("auth/callback", {
        access_token: hash.get("access_token"),
        refresh_token: hash.get("refresh_token"),
      });
      if (hash.get("type") === "recovery") return authPage("password");
    } catch (e) {
      return authPage("login", e.message);
    }
  }
  try {
    if (!(await api("auth/session")).present) return guestHome();
  } catch {
    return authPage("login", "Cannot reach the local server. Check that FastAPI is running.");
  }
  await openWorkspace();
}
// Workspace views
window.addEventListener("DOMContentLoaded", init);
// Navigation

const pages = {
  Overview: "layout-dashboard",
  Agents: "bot",
  Teams: "users",
  Workflows: "workflow",
  Analytics: "chart-column",
  Providers: "cpu",
};
const modes = {
  parallel: "Specialists work at the same time, then combine their answers.",
  sequential: "Each specialist receives the previous specialist’s output.",
  hierarchical: "A lead integrates the specialists’ drafts before final review.",
  conditional: "The planner decides whether a review and correction are needed.",
  consensus: "Specialists propose answers independently and vote before synthesis.",
};
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const opts = (items, value) =>
  items
    .map(([id, label]) => `<option value="${esc(id)}" ${id === value ? "selected" : ""}>${esc(label)}</option>`)
    .join("");
const models = () =>
  Object.entries(state.providers).flatMap(([p, x]) =>
    x.models.map((m) => [p + "|" + m, providerNames[p] + " · " + m]),
  );
const modelText = (a) => providerNames[a.provider] + " · " + a.model;
const btn = (action, text, glyph = "plus", cls = "primary", id = "") =>
  `<button type="button" class="${cls}" data-act="${action}" data-id="${esc(id)}">${glyph ? icon(glyph, 17) : ""}${text}</button>`;
const empty = (text) => `<p class="empty">${text}</p>`;
const tool = (act, name, g, id = "") =>
  `<button type="button" class="iconBtn" data-act="${act}" data-id="${id}" aria-label="${name}" title="${name}">${icon(g, 17)}</button>`;
function metrics() {
  const s = state.stats,
    total = s.completed + s.failed;
  const percent = (n) => (total ? ((100 * n) / total).toFixed(1) + "%" : "—");
  return `<div class="metrics">${[["Agents", s.agents, "bot"], ["Workflows", s.workflows, "workflow"], ["Tasks completed", s.tasks, "circle-check"], ["Success rate", percent(s.completed), "activity"], ...(page === "Analytics" ? [["Failure rate", percent(s.failed), "circle-alert"]] : [])].map(([label, value, g]) => `<div class="metric"><span>${label}</span><strong>${value}</strong></div>`).join("")}</div>`;
}
function runs(items) {
  return (
    items
      .map(
        (w) => `<button class="run-row" data-act="inspect" data-id="${w.id}">
    <span class="glyph purple">${icon("workflow")}</span><span class="run-label"><strong>${esc(w.prompt)}</strong><small>${cap(w.mode)} · ${date(w.created_at)}</small></span>
    ${statusTag(w.status)}${icon("chevron-right", 17)}</button>`,
      )
      .join("") || empty("Your workflows will appear here once you start a run.")
  );
}
function overview() {
  return `<section class="composer">
    <div class="row"><h2>What should your agents work on?</h2></div>
    <img class="team-art" src="/static/worktable.png" alt="">
    <textarea id="brief" maxlength="6000" rows="3" placeholder="Describe a task, a goal, or a problem to solve…"></textarea>
    <div class="spread">${btn("sample", "Try a sample", "play", "link")}${btn("compose", "Configure workflow", "settings-2")}</div>
    </section>${metrics()}
    <section class="panel"><div class="panel-head"><h3>Recent workflows</h3>${btn("history", "View all", "arrow-right", "link")}</div>${runs(state.workflows.slice(0, 5))}</section>
    <div class="spread"><h2>Your agents</h2>${btn("agents", "Manage agents", "arrow-right", "link")}</div>
    <div class="quick">${state.agents.map((a) => btn("agent", badge(a.role) + esc(a.name), null, "quick-agent", a.id)).join("")}</div>`;
}
function collection(team = false) {
  return `<div class="cards">${
    (team ? state.teams : state.agents)
      .map(
        (a) => `<article class="panel card">
    <div class="spread">${team ? '<span class="glyph purple">' + icon("users") + "</span>" : badge(a.role)}
    <div class="row">${tool(team ? "team" : "agent", "Edit", "pencil", a.id)}${tool("delete", "Delete", "trash-2", a.id)}</div></div>
    <h3>${esc(a.name)}</h3>
    <p>${esc(a.description || a.role || "")}</p>
    <div class="card-base"><small>${team ? a.members.length + " members" : esc(modelText(a))}</small>
    ${btn(team ? "useTeam" : "useAgent", "Run", "play", "link", a.id)}</div></article>`,
      )
      .join("") || empty("Create your first " + (team ? "team" : "agent") + " to get started.")
  }</div>`;
}
function table(head, rows) {
  return rows.length
    ? `<div class="table"><table><thead><tr>${head.map((h) => "<th>" + h + "</th>").join("")}</tr></thead><tbody>${rows.map((row) => "<tr>" + row.map((cell) => "<td>" + esc(cell) + "</td>").join("") + "</tr>").join("")}</tbody></table></div>`
    : empty("No measurements yet.");
}
function analytics() {
  return `${metrics()}<p>Rates use completed and failed workflows. Cancelled and active runs are excluded.</p>
    <section class="panel"><div class="panel-head"><h3>Provider usage</h3></div>
    ${table(
      ["Provider", "Calls", "Succeeded", "Fallbacks", "Avg. time", "Reported tokens"],
      state.stats.providers.map((p) => [
        providerNames[p.provider],
        p.calls,
        p.successes,
        p.fallbacks,
        p.latency + " ms",
        p.reported ? p.tokens + " (" + p.reported + "/" + p.calls + " calls)" : "Unavailable",
      ]),
    )}</section>
    <p>Includes connection tests. Token counts cover only calls with usage data.</p>
    <section class="panel"><div class="panel-head"><h3>Agent response times</h3></div>
    ${table(
      ["Agent", "Completed executions", "Average duration"],
      state.stats.responses.map((a) => [a.agent_name, a.executions, a.latency + " ms"]),
    )}</section>`;
}
function providerPage() {
  return `<p>Available models are checked against each provider’s catalog. A connection test sends a short prompt to the selected model.</p>
    <div class="cards providers">${Object.entries(state.providers)
      .map(
        ([p, v]) => `<article class="panel card">
    <div class="spread"><h3>${providerNames[p]}</h3>${statusTag(v.error || v.last_error ? "failed" : v.last_call ? "verified" : "available")}</div>
    <p>${esc(v.error || v.last_error || (v.last_call ? "Last call took " + v.latency + " ms" : "Catalog checked " + date(v.checked_at)))}</p>
    ${v.models.length ? `<select aria-label="${providerNames[p]} model">${opts(v.models.map((m) => [m, m]))}</select>${btn("test", "Test connection", "zap", "outline", p)}` : ""}
    <small class="test-result" role="status"></small></article>`,
      )
      .join("")}</div>`;
}
const actions = {
  history: () => go("Workflows"),
  agents: () => go("Agents"),
  inspect: (id) => inspect(id),
  agent: (id) => editAgent(id),
  team: (id) => editTeam(id),
  delete: (id) => removeItem(id),
  compose: () => compose($("#brief")?.value || ""),
  sample: () => compose(state.sample, "", "", true),
  useAgent: (id) => compose("", id),
  useTeam: (id) => compose("", "", id),
  refresh: async (_, b) => {
    const restore = loading(b, "Checking…");
    try {
      await api("providers?refresh=true");
      await reload();
    } finally {
      restore();
    }
  },
  test: async (p, b) => {
    const card = b.closest(".card"),
      restore = loading(b, "Testing…");
    const result = $(".test-result", card);
    try {
      const r = await api("providers/test", { provider: p, model: $("select", card).value });
      result.textContent = "Connected in " + r.duration_ms + " ms";
      $(".status", card).outerHTML = statusTag("verified");
      $("p", card).textContent = "Last call took " + r.duration_ms + " ms";
    } catch (e) {
      result.textContent = e.message;
      $(".status", card).outerHTML = statusTag("failed");
    } finally {
      restore();
    }
  },
  more: async (_, b) => {
    const restore = loading(b, "Loading…");
    try {
      const next = await api("workflows?offset=" + state.workflows.length);
      state.workflows.push(...next);
      navigate("Workflows");
      if (next.length < 30) $("[data-act=more]")?.remove();
    } finally {
      restore();
    }
  },
};
function navigate(name) {
  stopStream();
  page = name;
  run = null;
  document.title = page + " · SmartoAI";
  const views = {
    Overview: overview,
    Agents: () => collection(),
    Teams: () => collection(true),
    Providers: providerPage,
    Analytics: analytics,
    Workflows: () =>
      `<section class="panel">${runs(state.workflows)}</section>${state.workflows.length && state.workflows.length % 30 === 0 ? btn("more", "Load more", null, "outline") : ""}`,
  };
  const cta =
    page === "Agents"
      ? btn("agent", "New agent")
      : page === "Teams"
        ? btn("team", "New team")
        : page === "Providers"
          ? btn("refresh", "Refresh catalogs", "refresh-cw", "outline")
          : btn("compose", "New workflow");
  app.innerHTML = `<div class="shell">
    <aside>${brand}<nav>${Object.entries(pages)
      .map(([n, g]) => `<button class="${page === n ? "current" : ""}" data-page="${n}">${icon(g)}${n}</button>`)
      .join("")}</nav>
    <div class="account"><span class="avatar">${esc((state.email[0] || "U").toUpperCase())}</span><small>${esc(state.email)}</small>${tool("out", "Sign out", "log-out")}</div></aside>
    <div class="desk"><header class="top"><div class="row">${tool("menu", "Open navigation", "menu")}<span>Workspace</span>${icon("chevron-right", 15)}<b>${page}</b></div><div class="row">${tool("reload", "Refresh workspace", "refresh-cw")}${themeButton()}</div></header>
    <main class="content"><div class="spread"><h1>${page}</h1>${cta}</div>${views[page]()}</main></div></div>`;
  $$("nav button").forEach((b) => (b.onclick = () => go(b.dataset.page)));
  buttonEvents(app, {
    ...actions,
    out: logout,
    reload: () => reload(),
    menu: () => $(".shell").classList.toggle("opened"),
  });
  window.scrollTo(0, 0);
}
let generation = 0;
async function go(name) {
  navigate(name);
  const rev = ++generation;
  if (["Analytics", "Workflows", "Providers", "Overview"].includes(name)) {
    try {
      const next = await api("workspace");
      if (rev === generation && page === name && !run && state && !dialog.open && !$("#brief")?.value) {
        state = next;
        navigate(name);
      }
    } catch (e) {
      notify(e.message);
    }
  }
}
async function reload() {
  const name = page;
  state = await api("workspace");
  navigate(name);
}
function modal(title, body, save, send, danger = false) {
  dialog.innerHTML = `<div class="panel-head"><h2>${title}</h2>${tool("close", "Close", "x")}</div><form id="editor"><div class="fields">${body}<div role="alert" class="feedback"></div></div><div class="dialog-foot">${btn("close", "Cancel", null, "outline")}<button class="${danger ? "danger" : "primary"}">${save}</button></div></form>`;
  buttonEvents(dialog, { close: () => dialog.close() });
  const f = $("#editor");
  f.onsubmit = async (e) => {
    e.preventDefault();
    const restore = loading(e.submitter, "Please wait…");
    try {
      await send(Object.fromEntries(new FormData(f)), f);
      dialog.close();
    } catch (err) {
      $(".feedback", f).textContent = err.message;
      $(".feedback", f).scrollIntoView({ block: "nearest" });
    } finally {
      restore();
    }
  };
  dialog.showModal();
  return f;
}
const field = (label, name, val = "", max = 64, req = true) =>
  `<label>${label}<input name="${name}" value="${esc(val)}" maxlength="${max}" ${req ? "required" : ""}></label>`;
const area = (label, name, val = "", max = 500, req = false) =>
  `<label>${label}<textarea name="${name}" maxlength="${max}" ${req ? "required" : ""}>${esc(val)}</textarea></label>`;
const numberField = (label, name, val, min, max, step = 1) =>
  `<label>${label}<input type="number" name="${name}" min="${min}" max="${max}" step="${step}" value="${val}" required></label>`;
function editAgent(id) {
  const a = state.agents.find((x) => x.id === id) || {};
  const providers = Object.entries(state.providers)
    .filter(([, v]) => v.models.length)
    .map(([p]) => [p, providerNames[p]]);
  if (!providers.length) return notify("Check Providers for available models.");
  const f = modal(
    id ? "Edit agent" : "New agent",
    `<div class="pair">${field("Name", "name", a.name)}${field("Role", "role", a.role, 80)}</div>
    ${field("Description", "description", a.description, 500, false)}${area("System prompt", "system_prompt", a.system_prompt, 5000, true)}
    <div class="pair"><label>Provider<select name="provider">${opts(providers, a.provider)}</select></label><label>Model<select name="model" required></select></label></div>
    <div class="pair">${numberField("Temperature", "temperature", a.temperature ?? 0.35, 0, 1, 0.01)}${numberField("Max output tokens", "max_tokens", a.max_tokens || 1500, 128, 4096)}</div>`,
    "Save agent",
    async (data) => {
      await api("agents" + (id ? "/" + id : ""), data, id ? "PUT" : "POST");
      await reload();
    },
  );
  const fill = () =>
    (f.elements.model.innerHTML = opts(
      state.providers[f.elements.provider.value].models.map((m) => [m, m]),
      a.model,
    ));
  f.elements.provider.onchange = fill;
  fill();
}
function editTeam(id) {
  const team = state.teams.find((t) => t.id === id) || { members: [] };
  modal(
    id ? "Edit team" : "New team",
    `${field("Name", "name", team.name)}${field("Description", "description", team.description, 500, false)}
    <p>Select up to 8 agents. Override responsibilities and models for this team.</p>
    <div class="member-list">${state.agents
      .map((a) => {
        const m = team.members.find((x) => x.agent_id === a.id);
        return `<div class="member"><label class="inline"><input type="checkbox" value="${a.id}" ${m ? "checked" : ""}>${esc(a.name)}</label>
      <div class="override"><input placeholder="Team responsibility" aria-label="Responsibility" maxlength="600" value="${esc(m?.responsibility)}"><select aria-label="Model override">${opts([["", "Use agent default"], ...models()], m?.provider + "|" + m?.model)}</select></div></div>`;
      })
      .join("")}</div>`,
    "Save team",
    async (data) => {
      data.members = $$(".member input:checked", dialog).map((box) => {
        const root = box.closest(".member");
        const [provider, model] = $("select", root).value.split("|");
        return {
          agent_id: box.value,
          responsibility: $(".override input", root).value,
          ...(provider ? { provider, model } : {}),
        };
      });
      if (!data.members.length || data.members.length > 8) throw Error("Select between 1 and 8 agents.");
      await api("teams" + (id ? "/" + id : ""), data, id ? "PUT" : "POST");
      await reload();
    },
  );
}
function removeItem(id) {
  const key = page.toLowerCase(),
    name = state[key].find((x) => x.id === id).name;
  modal(
    "Delete " + esc(name) + "?",
    `<p>This permanently removes the ${key === "agents" ? "agent from your workspace and its teams" : "team"}. Completed workflow history will be kept.</p>`,
    "Delete",
    async () => {
      await api(key + "/" + id, null, "DELETE");
      await reload();
    },
    true,
  );
}
function compose(prompt = "", agent = "", team = "", sample = false) {
  const sampleRoles = ["Planner", "Analysis", "Writing", "Reviewer"];
  const sampleIds = sample
    ? sampleRoles.map((role) => state.agents.find((a) => a.role === role)?.id).filter(Boolean)
    : [];
  const f = modal(
    "New workflow",
    `${area("Task", "prompt", prompt, 6000, true)}
    <div class="pair"><label>Assign to<select name="source">${opts([["auto", "Automatic selection"], ["manual", "Choose agents"], ...state.teams.map((t) => [t.id, t.name])], team || (agent || sampleIds.length ? "manual" : "auto"))}</select></label>
    <label>Execution mode<select name="mode">${opts(
      Object.keys(modes).map((m) => [m, cap(m)]),
      "parallel",
    )}</select></label></div>
    <small id="hint"></small>
    <div id="choose">${state.agents.map((a) => `<label class="inline"><input type="checkbox" value="${a.id}" ${a.id === agent || sampleIds.includes(a.id) ? "checked" : ""}>${esc(a.name)}</label>`).join("")}</div>
    <details><summary>Execution limits</summary><div class="pair">${numberField("Max API calls", "calls", state.limits.calls, 3, state.limits.calls)}${numberField("Time limit (seconds)", "seconds", state.limits.seconds, 10, state.limits.seconds)}</div></details>
    <label class="inline"><input type="checkbox" name="fallback" checked>Allow fallback to other free-tier models and providers</label>
    <label class="inline"><input type="checkbox" name="approved" required>I approve sending the task and agent context to the selected providers and any enabled fallbacks.</label>
    <small>Agents can only produce text. They have no live web or code execution access.</small>`,
    "Run workflow",
    async (data, form) => {
      const body = {
        prompt: data.prompt,
        mode: data.mode,
        calls: +data.calls,
        seconds: +data.seconds,
        fallback: !!data.fallback,
        approved: !!data.approved,
      };
      if (data.source === "manual") {
        body.agent_ids = $$("#choose input:checked", form).map((b) => b.value);
        if (!body.agent_ids.length || body.agent_ids.length > 8) throw Error("Choose 1 to 8 agents.");
      } else if (data.source !== "auto") body.team_id = data.source;
      const w = await api("workflows", body);
      inspect(w.id);
    },
  );
  const update = () => {
    $("#choose").hidden = f.elements.source.value !== "manual";
    $("#hint").textContent = modes[f.elements.mode.value];
  };
  f.onchange = update;
  update();
}
// Live workflow

function isLive(w) {
  return ["pending", "running"].includes(w.status);
}
function inspect(id) {
  const trial = state.guest;
  const prefix = trial ? "guest/workflows/" : "workflows/";
  if (trial) {
    stopStream();
    run = null;
    app.innerHTML = `<div class="guest guest-detail">${guestHeader()}<main class="content"></main></div>`;
    hookGuest();
    window.scrollTo(0, 0);
  } else navigate("Workflows");
  ++generation;
  tab = "Task";
  selected = null;
  $(".content").innerHTML = busy("Opening workflow…");
  function listen() {
    const source = (stream = new EventSource("/api/" + prefix + id + "/events"));
    source.onmessage = (e) => {
      if (stream !== source) return;
      const data = JSON.parse(e.data);
      const w = data.workflow;
      if (!selected && data.tasks.length) selected = data.tasks[0].id;
      if (!isLive(w)) {
        stopStream();
        if (w.result && (!run || isLive(run.workflow))) tab = "Result";
        const row = state.workflows.find((x) => x.id === id);
        if (row) Object.assign(row, w);
        else state.workflows.unshift(w);
      }
      run = data;
      renderRun();
    };
    source.onerror = async () => {
      if (stream !== source) return;
      source.close();
      try {
        const latest = await api(prefix + id);
        if (stream !== source) return;
        run = latest;
        renderRun();
        if (isLive(run.workflow)) reconnect = setTimeout(listen, 1200);
      } catch (e) {
        notify(e.message);
        if (state) trial ? guestHome() : navigate("Workflows");
      }
    };
  }
  listen();
}
function graph(tasks) {
  if (!tasks.length) return empty("Preparing the plan…");
  const rows = [],
    pos = new Map();
  for (const t of tasks) {
    const depth = Math.max(0, ...t.deps.map((id) => (pos.get(id)?.depth ?? 0) + 1));
    (rows[depth] ??= []).push(t);
    pos.set(t.id, { depth });
  }
  const width = rows.length * 232 - 12,
    height = Math.max(...rows.map((a) => a.length)) * 110 + 16;
  rows.forEach((row, i) =>
    row.forEach((t, j) =>
      Object.assign(pos.get(t.id), { x: i * 232 + 17, y: (height - row.length * 110) / 2 + j * 110 + 13 }),
    ),
  );
  const edges = tasks
    .map((t) => {
      const to = pos.get(t.id);
      return t.deps
        .map((id) => {
          const from = pos.get(id),
            x = from.x + 186,
            y = from.y + 42,
            tx = to.x,
            ty = to.y + 42;
          const hot = selected === id || selected === t.id;
          const linked = run.messages.some((m) => m.source_id === id && m.target_id === t.id);
          const lane = y < height / 2 ? 9 : height - 9;
          const path =
            to.depth - from.depth === 1
              ? `M${x} ${y} C${x + 28} ${y},${tx - 28} ${ty},${tx} ${ty}`
              : `M${x} ${y} C${x + 36} ${y},${x + 5} ${lane},${x + 48} ${lane} H${tx - 48} C${tx - 5} ${lane},${tx - 36} ${ty},${tx} ${ty}`;
          return `<path class="${linked ? "sent" : ""} ${hot ? "hot" : ""}" d="${path}" marker-end="url(#arrow)"/>`;
        })
        .join("");
    })
    .join("");
  return `<div class="graph"><div class="canvas" style="width:${width}px;height:${height}px">
    <svg class="edges" width="${width}" height="${height}"><defs><marker id="arrow" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><polygon points="0,0 6,3 0,6" fill="#65768b"/></marker></defs>${edges}</svg>
    ${tasks
      .map((t) => {
        const { x, y } = pos.get(t.id);
        return `<button style="left:${x}px;top:${y}px" class="node ${selected === t.id ? "picked" : ""}" data-act="node" data-id="${t.id}"><span class="row">${badge(t.role)}<b>${esc(t.agent_name)}</b></span><span class="spread">${esc(t.kind)}${statusTag(t.status)}</span></button>`;
      })
      .join("")}</div></div>`;
}
function inspector() {
  const t = run.tasks.find((x) => x.id === selected);
  const name = (id) => {
    const a = run.tasks.find((x) => x.id === id);
    return a ? a.agent_name + " · " + a.kind : "Workflow";
  };
  const block = (label, value) => `<h4>${label}</h4><pre>${esc(value || "—")}</pre>`;
  const output = {
    Task: () => {
      if (!t) return empty("Choose a task in the graph.");
      const calls = run.executions.filter((e) => e.task_id === t.id);
      return `<div class="spread"><h3>${esc(name(t.id))}</h3>${statusTag(t.status)}</div>
        ${block("Assignment", t.assignment)}${block("Dependencies", t.deps.map(name).join(", ") || "None")}
        ${t.error ? block("Error", t.error) : ""}
        <details><summary>Input and shared context</summary><pre>${esc(t.input || "Waiting for dependencies.")}</pre></details>
        ${block("Output", t.output)}
        ${calls
          .map(
            (
              c,
            ) => `<h4>${esc(c.agent_name)} · ${esc(c.status)} · ${c.duration_ms == null ? "Time unavailable" : c.duration_ms + " ms"}</h4>
          ${run.logs.some(l=>l.task_id===t.id&&l.message.startsWith("Cached response")) && !run.usage.some(u=>u.execution_id===c.id)
            ? "<p>Reused a cached response · 0 new tokens</p>" : table(
          ["Provider", "Model", "Duration", "Tokens", "Response"],
          run.usage
            .filter((u) => u.execution_id === c.id)
            .map((u) => [
              providerNames[u.provider],
              u.model + (u.fallback ? " (fallback)" : ""),
              u.duration_ms + " ms",
              u.tokens ?? "Unavailable",
              u.error || "Success",
            ]),
        )}`,
          )
          .join("")}`;
    },
    Result: () =>
      run.html
        ? `<div class="spread"><h3>Final response</h3>${btn("copy", "Copy Markdown", "copy", "outline")}</div><article class="markdown">${run.html}</article>`
        : empty(run.workflow.error || "No final response yet."),
    Messages: () =>
      run.messages
        .map(
          (m) =>
            `<details><summary>${esc(name(m.source_id))} → ${esc(name(m.target_id))}</summary><pre>${esc(m.content)}</pre></details>`,
        )
        .join("") || empty("No agent messages yet."),
    Timeline: () =>
      run.logs
        .map(
          (l) =>
            `<div class="event"><time>${new Date(l.created_at).toLocaleTimeString()}</time><b>${esc(name(l.task_id))}</b><span>${esc(l.message)}</span></div>`,
        )
        .join("") || empty("Waiting for events."),
  };
  return `<div class="tabs">${Object.keys(output)
    .map((k) => btn("tab", k, null, k === tab ? "active" : "", k))
    .join("")}</div><div class="inspect">${output[tab]()}</div>`;
}
function fitGraph() {
  const canvas = $(".canvas");
  if (canvas)
    canvas.style.zoom = Math.max(
      0.8,
      Math.min(1, (canvas.parentElement.clientWidth - 1) / parseFloat(canvas.style.width)),
    );
}
window.addEventListener("resize", fitGraph);
function renderRun() {
  const w = run.workflow,
    left = $(".graph")?.scrollLeft || 0,
    top = $(".graph")?.scrollTop || 0;
  const opened = $$(".inspect details").map((d) => d.open);
  $(".content").innerHTML =
    `<div class="spread">${btn("back", state.guest ? "Guest workspace" : "Workflows", "arrow-left", "link")}
    <div class="row">${statusTag(w.status)}${isLive(w) ? btn("cancel", "Cancel", "circle-stop", "outline") : state.guest ? (state.remaining ? btn("another", "New task", "plus", "primary") : btn("register", "Sign in to continue", "arrow-right", "primary")) : btn("repeat", "Run again", "play", "outline")}</div></div>
    <div class="run-title"><h2>${esc(w.prompt)}</h2><p>${cap(w.mode)} · ${date(w.created_at)} · ${run.usage.length} / ${w.budget.calls} calls · ${run.logs.filter(l=>l.message.startsWith("Cached response")).length} cached · ${w.budget.seconds}s limit</p></div>
    ${w.error || run.storage_error ? `<div class="feedback">${esc(w.error || run.storage_error)}</div>` : ""}
    <section class="panel"><div class="panel-head"><h3>Workflow graph</h3><small>Solid lines show delivered messages</small></div>${graph(run.tasks)}</section>
    <section class="panel">${inspector()}</section>`;
  fitGraph();
  $(".graph")?.scrollTo(left, top);
  $$(".inspect details").forEach((el, i) => (el.open = !!opened[i]));
  $$(".markdown a").forEach((a) => {
    if (!/^https?:\/\//i.test(a.getAttribute("href"))) a.removeAttribute("href");
    else {
      a.rel = "noopener noreferrer";
      a.target = "_blank";
    }
  });
  buttonEvents($(".content"), {
    back: () => (state.guest ? guestHome() : go("Workflows")),
    another: () => guestHome(),
    register: () => authPage("login"),
    cancel: async (_, b) => {
      const done = loading(b, "Cancelling…");
      try {
        await api((state.guest ? "guest/" : "") + "workflows/" + w.id + "/cancel", {});
      } finally {
        done();
      }
    },
    repeat: () => compose(w.prompt, "", w.team_id || ""),
    node: (id) => {
      selected = id;
      tab = "Task";
      renderRun();
    },
    tab: (t) => {
      tab = t;
      renderRun();
    },
    copy: async () => {
      await navigator.clipboard.writeText(w.result);
      notify("Markdown copied.");
    },
  });
}

// Guest workspace
const examples = [
  [
    "brain-circuit",
    "Brainstorm ideas",
    "Suggest five original, low-cost ways for a neighborhood bookstore to bring in new readers. Compare effort and impact, then recommend one.",
    "auto",
  ],
  [
    "chart-column",
    "Compare options",
    "Compare a four-day workweek with flexible hours for a small remote team. Outline trade-offs and propose a two-week experiment.",
    "Data analysis",
  ],
  [
    "code-xml",
    "Review code",
    "Review this JavaScript function for edge cases and suggest a safer version with tests.\n\nfunction average(values) {\n  return values.reduce((a,b)=>a+b) / values.length;\n}",
    "Code review",
  ],
  [
    "pen-line",
    "Write a brief",
    "Write a one-page launch brief for a community tool library. Include the audience, key message, launch activities, and success measures.",
    "Content generation",
  ],
];
function guestHeader() {
  return `<header class="mast"><button data-act="home" aria-label="SmartoAI home">${brand}</button>
    <div class="row">${btn("help", "How it works", null, "help-btn")}
    ${themeButton()}${btn("signin", "Sign in", null, "ink-btn")}</div></header>`;
}
function howItWorks() {
  dialog.innerHTML = `<div class="panel-head"><h2>How SmartoAI works</h2>${tool("close", "Close", "x")}</div>
    <div class="fields guide">
    <h3>1. Give your team a task</h3><p>Choose a team or let SmartoAI match agents to your prompt. Select a workflow to decide how the agents work together.</p>
    <h3>2. Watch the handoffs</h3><p>Run task sends your prompt and agent context to configured AI providers. These may include Gemini, Groq, OpenRouter or Cloudflare, with fallback if one fails. Leave out sensitive details. Agents can’t browse the web or run code.</p>
    <h3>3. Inspect the result</h3><p>Select a node to read the agent’s input and output. The Result tab contains the combined answer.</p>
    <p>Each accepted guest run uses one of three prompts in this browser, including cancelled runs. Copy your results within 30 minutes. Sign in before running a new task to save it to your workspace.</p>
    <button class="primary" data-act="close">Got it</button></div>`;
  buttonEvents(dialog, { close: () => dialog.close() });
  dialog.showModal();
}
function hookGuest() {
  buttonEvents(app, {
    home: () => guestHome(),
    help: howItWorks,
    signin: () => authPage(),
    signup: () => authPage("signup"),
    inspect: (id) => inspect(id),
  });
}
function picker(key, label, glyph, pairs) {
  return `<label class="picker">${icon(glyph)}<span></span>${icon("chevron-down")}
    <select aria-label="${label}" name="${key}">${opts(pairs, pairs[0][0])}</select></label>`;
}
function counter(left) {
  return `<span class="meter" aria-hidden="true">${[0, 1, 2].map((n) => `<i class="${n < left ? "filled" : ""}"></i>`).join("")}</span>
    <span>${left} free prompt${left === 1 ? "" : "s"} left</span>`;
}
let guestDraft = "";
async function guestHome() {
  stopStream();
  dialog.close();
  run = null;
  state = null;
  const rev = ++generation;
  document.title = "SmartoAI · Guest workspace";
  app.innerHTML = `<div class="guest">${guestHeader()}<main class="loading">${busy("Opening guest workspace…")}</main></div>`;
  hookGuest();
  let data;
  try {
    data = await api("guest");
  } catch (e) {
    if (rev === generation && $(".guest .loading")) {
      $(".guest .loading").innerHTML =
        `<h1>Guest workspace</h1><p>${esc(e.message)}</p>${btn("home", "Retry", "refresh-cw", "outline")}`;
      hookGuest();
    }
    return;
  }
  if (rev !== generation || !$(".guest .loading")) return;
  state = { ...data, guest: true };
  const left = state.remaining;
  const teams = [["auto", "Auto team"], ...state.teams.map((t) => [t, t])];
  const history = state.workflows.length
    ? `<section class="guest-history"><div class="panel-head"><h3>Recent tasks</h3><small>Available for 30 minutes</small></div>${runs([...state.workflows].reverse())}</section>`
    : "";
  app.innerHTML = `<div class="guest">${guestHeader()}
    <main class="guest-start">
      <img class="team-art" src="/static/worktable.png" width="2172" height="724" alt="Three illustrated agents researching, coding, and writing at a shared desk">
      <h1>${left ? "What should we work on?" : "Keep working with your team"}</h1>
      <p class="intro">${left ? "Give your AI agents a task and watch them work together" : "You’ve used your three guest prompts. Sign in to run more tasks and save your work."}</p>
      ${
        left
          ? `<form id="trial">
        <textarea name="prompt" rows="3" maxlength="2400" minlength="3" aria-label="Task" placeholder="Describe a task for your agents…" required>${esc(guestDraft)}</textarea>
        <div class="bar">
          ${picker("team", "Agent team", "users", teams)}
          ${picker(
            "mode",
            "Workflow mode",
            "workflow",
            Object.keys(modes).map((m) => [m, cap(m)]),
          )}
          <button type="submit" class="primary send" title="Run task (Ctrl + Enter)">Run task ${icon("arrow-right")}</button>
        </div></form>
        <div class="feedback" role="alert"></div>
        <div class="examples">${examples.map(([glyph, name], i) => btn("example", name, glyph, "example", i)).join("")}</div>`
          : `<div class="row gate">${btn("signin", "Sign in", "arrow-right", "primary")}${btn("signup", "Create account", null, "outline")}</div>`
      }
      ${history}
    </main>
    <footer class="guest-footer"><div class="quota">${counter(left)}</div><span class="sep"></span>
      <button data-act="signin">Sign in to save workflows ${icon("arrow-right")}</button></footer>
  </div>`;
  hookGuest();
  window.scrollTo(0, 0);
  if (!left) return;
  const f = $("#trial"),
    prompt = f.elements.prompt;
  const sync = () => {
    $$(".picker", f).forEach((label) => {
      const field = $("select", label);
      $("span", label).textContent = field.selectedOptions[0].textContent;
      label.title = modes[field.value] || field.selectedOptions[0].textContent;
    });
  };
  f.onchange = sync;
  sync();
  buttonEvents(app, {
    example: (i) => {
      prompt.value = guestDraft = examples[i][2];
      f.elements.team.value = examples[i][3];
      sync();
      prompt.focus();
    },
  });
  prompt.oninput = () => {
    guestDraft = prompt.value;
    $(".guest-start .feedback").textContent = "";
  };
  prompt.onkeydown = (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      f.requestSubmit();
    }
  };
  f.onsubmit = async (e) => {
    e.preventDefault();
    const b = $(".send", f);
    if (b.disabled) return;
    const feedback = $(".guest-start .feedback");
    if (prompt.value.trim().length < 3) {
      feedback.textContent = "Describe your task in at least three characters.";
      return;
    }
    const restore = loading(b, "Starting…");
    const data = Object.fromEntries(new FormData(f));
    feedback.textContent = "";
    try {
      const next = await api("guest/workflows", { ...data, approved: true });
      guestDraft = "";
      if (!f.isConnected) return;
      state.remaining = next.remaining;
      inspect(next.id);
    } catch (e) {
      if (e.status === 429 && e.message.includes("three guest")) {
        await guestHome();
        return;
      }
      feedback.textContent = e.message;
    } finally {
      restore();
    }
  };
}
