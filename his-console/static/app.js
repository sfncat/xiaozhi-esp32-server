"use strict";

/* 通用渲染器：只认 schema + view 两个契约，不认识任何具体业务。
   新增业务只改 config.json；这里不需要加代码。 */

const state = {
  schema: null,
  view: null,
  group: null,
  filter: "",
  outputs: {},
  settingsOpen: false,
};

const $ = (id) => document.getElementById(id);

function esc(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function icon(name) {
  return `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

const STATE_TEXT = { ok: "正常", warn: "告警", bad: "异常", error: "错误", disabled: "停用", muted: "未知" };

function stateBadge(value) {
  const known = STATE_TEXT[value] ? value : "muted";
  return `<span class="badge badge--${known}"><span class="dot"></span>${esc(STATE_TEXT[known])}</span>`;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (response.status === 401) { showLogin("会话已过期，请重新登录"); throw new Error("unauthorized"); }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function showLogin(message) {
  $("app").classList.add("hidden");
  $("login").classList.remove("hidden");
  $("login-error").textContent = message || "";
  state.settingsOpen = false;
  $("password").focus();
}

function showApp() {
  $("login").classList.add("hidden");
  $("app").classList.remove("hidden");
}

/* ------------------------------------------------------------------ schema */

function renderNav() {
  const groups = state.schema.groups || [];
  $("nav").innerHTML = groups.map((group) => `
    <button type="button" class="nav__item${!state.settingsOpen && group.id === state.group ? " is-active" : ""}"
            data-group="${esc(group.id)}" aria-current="${!state.settingsOpen && group.id === state.group ? "page" : "false"}">
      ${icon("layers")}
      <span class="nav__label">${esc(group.name)}</span>
      <span class="nav__count">${esc(group.count)}</span>
    </button>`).join("") + `
    <button type="button" class="nav__item nav__item--settings${state.settingsOpen ? " is-active" : ""}"
            data-settings="1" aria-current="${state.settingsOpen ? "page" : "false"}">
      ${icon("settings")}
      <span class="nav__label">设置</span>
    </button>`;
  $("brand-title").textContent = state.schema.title || "HIS 管理控制台";
  $("brand-sub").textContent = state.schema.subtitle || "";
  document.title = (state.schema.title || "HIS 管理控制台");
}

function renderConfigHealth() {
  const errors = (state.schema && state.schema.errors) || [];
  const box = $("config-health");
  if (!errors.length) { box.classList.add("hidden"); box.innerHTML = ""; return; }
  box.classList.remove("hidden");
  box.className = "banner banner--warn";
  box.innerHTML = `<strong>配置体检：${errors.length} 处问题</strong>
    <ul>${errors.map((e) => `<li><code>${esc(e.scope)}</code> ${esc(e.message)}</li>`).join("")}</ul>`;
}

/* ------------------------------------------------------------------- views */

function groupById(id) {
  return (state.schema.groups || []).find((g) => g.id === id) || null;
}

async function loadView(refresh) {
  const group = groupById(state.group);
  const aggregate = !group || group.kind === "summary";
  const query = new URLSearchParams();
  if (!aggregate) query.set("group", group.id);
  if (refresh) query.set("refresh", "1");
  const data = await api("/api/view?" + query.toString());
  state.view = data;
  renderView();
}

function renderKpis() {
  const summary = state.view.summary || {};
  const items = [
    ["资源", summary.total, "muted"],
    ["正常", summary.ok, "ok"],
    ["告警", summary.warn, "warn"],
    ["异常", summary.bad, "bad"],
    ["停用", summary.disabled, "muted"],
  ];
  $("kpis").innerHTML = items.map(([label, value, tone]) => `
    <div class="kpi kpi--${tone}">
      <span class="kpi__label">${label}</span>
      <strong class="kpi__value">${esc(value === undefined ? 0 : value)}</strong>
    </div>`).join("");
  $("stamp").textContent = state.view.generated_at
    ? `数据 ${state.view.generated_at.slice(11)}${state.view.cached ? "（缓存）" : ""}` : "";
}

function matchFilter(resource) {
  if (!state.filter) return true;
  const hay = [resource.name, resource.id, resource.kind, resource.detail,
    (resource.tags || []).join(" "), (resource.note || "")].join(" ").toLowerCase();
  return hay.includes(state.filter);
}

function renderMetrics(resource) {
  if (!resource.metrics || !resource.metrics.length) return "";
  return `<dl class="metrics">${resource.metrics.map((m) => `
    <div class="metric metric--${esc(m.tone || "muted")}">
      <dt>${esc(m.label)}</dt>
      <dd>${esc(m.value)}</dd>
      ${m.hint ? `<small class="metric__hint">${esc(m.hint)}</small>` : ""}
    </div>`).join("")}</dl>`;
}

function renderSection(section) {
  const title = esc(section.title || "");
  if (section.type === "table") {
    const head = (section.columns || []).map((c) => `<th scope="col">${esc(c)}</th>`).join("");
    const rows = (section.rows || []).map((row) => `<tr>${row.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("");
    return `<section class="blk"><h4>${title}</h4>
      <div class="tablewrap"><table class="table"><thead><tr>${head}</tr></thead><tbody>${rows || `<tr><td colspan="${(section.columns || [1]).length}" class="tiny">（空）</td></tr>`}</tbody></table></div></section>`;
  }
  if (section.type === "kv") {
    const rows = (section.rows || []).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
    return `<section class="blk"><h4>${title}</h4><dl class="kv">${rows}</dl></section>`;
  }
  if (section.type === "list") {
    return `<section class="blk"><h4>${title}</h4><pre class="log">${esc((section.items || []).join("\n"))}</pre></section>`;
  }
  return `<section class="blk"><h4>${title}</h4><pre class="log">${esc(section.text || "")}</pre></section>`;
}

function renderActions(resource) {
  const actions = resource.actions || [];
  if (!actions.length) return `<p class="tiny">无可用动作（只读）</p>`;
  return `<div class="actions">${actions.map((a) => `
    <button type="button" class="btn btn--sm act" data-resource="${esc(resource.id)}"
            data-action="${esc(a.id)}" data-confirm="${a.confirm ? "1" : "0"}"
            title="${esc(a.note || "")}">${icon("pulse")}${esc(a.label)}</button>`).join("")}</div>`;
}

function renderCard(resource) {
  const output = state.outputs[resource.id];
  const sections = resource.sections || [];
  return `<article class="card card--${esc(resource.state)}" data-id="${esc(resource.id)}">
    <header class="card__head">
      <div>
        <h3 class="card__title">${esc(resource.name)}</h3>
        <p class="card__meta tiny"><code>${esc(resource.id)}</code> · ${esc(resource.kind)}</p>
      </div>
      ${stateBadge(resource.state)}
    </header>
    ${(resource.tags || []).length ? `<ul class="tags">${resource.tags.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>` : ""}
    ${renderMetrics(resource)}
    ${resource.detail ? `<p class="card__detail">${esc(resource.detail)}</p>` : ""}
    ${resource.note ? `<p class="card__note tiny">${esc(resource.note)}</p>` : ""}
    ${renderActions(resource)}
    ${output ? `<pre class="log log--out" aria-live="polite">${esc(output)}</pre>` : ""}
    ${sections.length ? `<details class="more"><summary>明细 ${sections.length} 段${icon("chevron")}</summary>
      ${sections.map(renderSection).join("")}</details>` : ""}
  </article>`;
}

function renderSummaryTable() {
  const rows = (state.view.resources || []).filter(matchFilter).map((r) => `
    <tr>
      <td><strong>${esc(r.name)}</strong><br><code class="tiny">${esc(r.id)}</code></td>
      <td>${stateBadge(r.state)}</td>
      <td class="tiny">${esc(r.kind)}</td>
      <td>${(r.metrics || []).slice(0, 2).map((m) => `<span class="pill">${esc(m.label)} ${esc(m.value)}</span>`).join(" ")}</td>
      <td class="tiny">${esc(r.detail)}</td>
    </tr>`).join("");
  return `<div class="tablewrap"><table class="table table--wide">
    <thead><tr><th scope="col">资源</th><th scope="col">状态</th><th scope="col">类型</th><th scope="col">关键指标</th><th scope="col">说明</th></tr></thead>
    <tbody>${rows || `<tr><td colspan="5" class="tiny">没有匹配的资源</td></tr>`}</tbody></table></div>`;
}

function renderView() {
  const settings = state.settingsOpen;
  $("settings-panel").classList.toggle("hidden", !settings);
  $("kpis").classList.toggle("hidden", settings);
  $("cards").classList.toggle("hidden", settings);
  $("empty").classList.toggle("hidden", settings || (state.view.resources || []).filter(matchFilter).length > 0);
  $("config-health").classList.toggle("hidden", settings || !((state.schema && state.schema.errors) || []).length);
  $("search-box").classList.toggle("hidden", settings);
  $("refresh").classList.toggle("hidden", settings);
  if (settings) {
    $("view-title").textContent = "设置";
    $("view-note").textContent = "管理口令与系统选项";
    return;
  }
  const group = groupById(state.group);
  $("view-title").textContent = group ? group.name : "总览";
  $("view-note").textContent = group ? (group.note || "") : "";
  renderKpis();
  const resources = (state.view.resources || []).filter(matchFilter);
  $("empty").classList.toggle("hidden", resources.length > 0);
  // 窄屏表格会横向裁切，总览改用卡片，保证首屏可读。
  const narrow = window.matchMedia("(max-width: 700px)").matches;
  if ((!group || group.kind === "summary") && !narrow) {
    $("cards").className = "cards cards--wide";
    $("cards").innerHTML = renderSummaryTable();
  } else {
    $("cards").className = "cards";
    $("cards").innerHTML = resources.map(renderCard).join("");
  }
}

/* ----------------------------------------------------------------- actions */

async function runAction(button) {
  const resourceId = button.dataset.resource;
  const actionId = button.dataset.action;
  if (button.dataset.confirm === "1" && !window.confirm("该动作会改变状态，确认执行？")) return;
  button.disabled = true;
  state.outputs[resourceId] = "执行中…";
  renderView();
  try {
    const data = await api(`/api/action/${encodeURIComponent(resourceId)}/${encodeURIComponent(actionId)}`, {
      method: "POST", body: "{}",
    });
    const lines = [
      data.ok ? "OK" : "FAILED",
      data.notice || "",
      data.error || "",
      data.output || "",
      data.stdout || "",
      data.stderr ? "STDERR: " + data.stderr : "",
      data.duration_ms !== undefined ? `(${data.duration_ms}ms)` : "",
    ].filter(Boolean);
    state.outputs[resourceId] = lines.join("\n");
  } catch (exc) {
    if (exc.message !== "unauthorized") state.outputs[resourceId] = "调用失败: " + exc.message;
  }
  button.disabled = false;
  renderView();
}

/* -------------------------------------------------------------------- boot */

async function boot() {
  const session = await api("/api/session").catch((exc) => ({ error: exc.message }));
  if (session.error) { showLogin(session.error); return; }
  if (!session.authenticated) {
    showLogin(session.env_ready ? "" : "服务端未配置登录环境变量");
    return;
  }
  showApp();
  state.schema = await api("/api/schema");
  state.group = (state.schema.groups[0] || {}).id || null;
  renderNav();
  renderConfigHealth();
  await loadView(false);
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/login", { method: "POST", body: JSON.stringify({ password: $("password").value }) });
    $("password").value = "";
    await boot();
  } catch (exc) {
    $("login-error").textContent = exc.message;
  }
});

$("logout").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST", body: "{}" }).catch(() => {});
  state.schema = null; state.view = null; state.outputs = {}; state.settingsOpen = false;
  showLogin("");
});

$("nav").addEventListener("click", async (event) => {
  const button = event.target.closest(".nav__item");
  if (!button) return;
  if (button.dataset.settings) {
    state.settingsOpen = true;
    renderNav();
    renderView();
    $("current-password").focus();
    return;
  }
  state.settingsOpen = false;
  state.group = button.dataset.group;
  renderNav();
  await loadView(false).catch((exc) => { if (exc.message !== "unauthorized") $("cards").innerHTML = `<p class="tiny">${esc(exc.message)}</p>`; });
});

$("password-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const current = $("current-password").value;
  const next = $("new-password").value;
  const confirm = $("confirm-password").value;
  const message = $("password-message");
  message.textContent = "";
  message.className = "settings__msg";
  if (!current || !next) { message.textContent = "当前口令和新口令都必须填写"; message.classList.add("is-error"); return; }
  if (next.length < 8 || next.length > 128) { message.textContent = "新口令长度需在 8–128 位之间"; message.classList.add("is-error"); return; }
  if (next !== confirm) { message.textContent = "两次输入的新口令不一致"; message.classList.add("is-error"); return; }
  if (next === current) { message.textContent = "新口令不能与当前口令相同"; message.classList.add("is-error"); return; }
  const button = event.submitter || event.target.querySelector("button[type=submit]");
  button.disabled = true;
  try {
    await api("/api/password", {
      method: "POST",
      body: JSON.stringify({ current_password: current, new_password: next }),
    });
    $("current-password").value = "";
    $("new-password").value = "";
    $("confirm-password").value = "";
    message.textContent = "口令已更新，下次登录请使用新口令";
    message.classList.add("is-ok");
  } catch (exc) {
    if (exc.message !== "unauthorized") {
      message.textContent = "修改失败：" + exc.message;
      message.classList.add("is-error");
    }
  } finally {
    button.disabled = false;
  }
});

$("refresh").addEventListener("click", async () => {
  state.outputs = {};
  await loadView(true).catch((exc) => { if (exc.message !== "unauthorized") $("stamp").textContent = exc.message; });
});

$("filter").addEventListener("input", (event) => {
  state.filter = event.target.value.trim().toLowerCase();
  if (state.view) renderView();
});

$("cards").addEventListener("click", (event) => {
  const button = event.target.closest("button.act");
  if (button) runAction(button);
});

boot().catch((exc) => showLogin(exc.message));
