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
  operationsOpen: false,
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

// 操作状态：已受理（只有意图）/ 执行中（保留）/ 成功 / 失败 / 结果未知。
const OP_STATUS = {
  accepted: "已受理", running: "执行中", pending: "执行中",
  success: "成功", failed: "失败", unknown: "结果未知",
};
function opStatusText(value) {
  return OP_STATUS[value] || value || "已受理";
}
function opStatusTone(value) {
  if (value === "success") return "ok";
  if (value === "failed") return "bad";
  if (value === "unknown") return "warn";
  return "muted";
}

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
    ["未知", summary.muted || 0, "muted"],
    ["停用", summary.disabled, "muted"],
  ];
  // A2 摘要：配置体检问题数与数据陈旧数（通用聚合，无业务硬编码）。
  if (summary.config_errors !== undefined) {
    items.push(["配置问题", summary.config_errors, summary.config_errors ? "warn" : "ok"]);
  }
  if (summary.stale !== undefined) {
    items.push(["数据陈旧", summary.stale, summary.stale ? "warn" : "ok"]);
  }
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
  if (section.type === "timeline") {
    const rows = (section.items || []).map((it) => {
      const send = it.direction === "send";
      const badge = send ? "发出" : "收到";
      return `<details class="tl-item ${send ? "tl-send" : "tl-recv"}">
        <summary class="tl-head">
          <span class="tl-badge">${badge}</span>
          <span class="tl-time">${esc(it.time || "")}</span>
          <span class="tl-summary" title="${esc(it.summary || "")}">${esc(it.summary || "")}</span>
          <span class="tl-source">${esc(it.source || "")}</span>
        </summary>
        <pre class="log tl-detail">${esc(it.detail || "")}</pre>
      </details>`;
    }).join("");
    return `<section class="blk"><h4>${title}</h4><div class="tl">${rows || '<p class="tiny">（空）</p>'}</div></section>`;
  }
  return `<section class="blk"><h4>${title}</h4><pre class="log">${esc(section.text || "")}</pre></section>`;
}

function renderActions(resource) {
  const actions = resource.actions || [];
  if (!actions.length) return `<p class="tiny">无可用动作（只读）</p>`;
  return `<div class="actions">${actions.map((a) => `
    <button type="button" class="btn btn--sm act" data-resource="${esc(resource.id)}"
            data-action="${esc(a.id)}" data-confirm="${a.confirm ? "1" : "0"}"
            data-readonly="${a.readonly ? "1" : "0"}"
            data-params="${a.params ? "1" : "0"}"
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

function renderFullCard(resource) {
  const sections = resource.sections || [];
  return `<article class="card card--${esc(resource.state)} card--full">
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
    ${sections.map(renderSection).join("")}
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
  const ops = state.operationsOpen;
  const panel = settings || ops;
  $("settings-panel").classList.toggle("hidden", !settings);
  $("operations-panel").classList.toggle("hidden", !ops);
  $("kpis").classList.toggle("hidden", panel);
  $("cards").classList.toggle("hidden", panel);
  $("empty").classList.toggle("hidden", panel || (state.view.resources || []).filter(matchFilter).length > 0);
  $("config-health").classList.toggle("hidden", panel || !((state.schema && state.schema.errors) || []).length);
  $("search-box").classList.toggle("hidden", panel);
  $("refresh").classList.toggle("hidden", panel);
  $("ops").setAttribute("aria-pressed", ops ? "true" : "false");
  if (settings) {
    $("view-title").textContent = "设置";
    $("view-note").textContent = "管理口令与系统选项";
    return;
  }
  if (ops) {
    $("view-title").textContent = "操作审计";
    $("view-note").textContent = "写动作的意图 / 结果追踪（操作 ID）";
    loadOperations();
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
  } else if (group && group.kind === "full") {
    // 整页分组：单列全宽，明细默认铺开（流水这类时间线要看得全）。
    $("cards").className = "cards cards--wide";
    $("cards").innerHTML = resources.map(renderFullCard).join("");
  } else {
    $("cards").className = "cards";
    $("cards").innerHTML = resources.map(renderCard).join("");
  }
}

/* ----------------------------------------------------------------- actions */

async function runAction(button) {
  const resourceId = button.dataset.resource;
  const actionId = button.dataset.action;
  // 写动作（非只读）或标记了 confirm 的动作，走服务端二次确认。
  const needsConfirm = button.dataset.confirm === "1" || button.dataset.readonly === "0";
  button.disabled = true;
  state.outputs[resourceId] = "执行中…";
  renderView();
  const url = `/api/action/${encodeURIComponent(resourceId)}/${encodeURIComponent(actionId)}`;
  try {
    // 需要参数的动作（C2 配置发布）：先要一份候选 JSON（试点用 prompt，后续可换表单）。
    let params = null;
    if (button.dataset.params === "1") {
      const raw = window.prompt("输入候选参数（JSON 对象，只写要改的字段）", "{}");
      if (raw === null) {
        delete state.outputs[resourceId];
        button.disabled = false;
        renderView();
        return;
      }
      try {
        params = JSON.parse(raw);
      } catch (exc) {
        throw new Error("候选不是合法 JSON：" + exc.message);
      }
      if (typeof params !== "object" || params === null || Array.isArray(params)) {
        throw new Error("候选必须是 JSON 对象");
      }
    }
    const payload = (token) => {
      const body = {};
      if (token) body.confirm_token = token;
      if (params) body.params = params;
      return body;
    };
    let token = null;
    if (needsConfirm) {
      const preparedBody = { prepare: true };
      if (params) preparedBody.params = params;
      const prepared = await api(url, { method: "POST", body: JSON.stringify(preparedBody) });
      if (!prepared || !prepared.ok) throw new Error((prepared && prepared.error) || "确认发起失败");
      if (!window.confirm(`确认执行：${prepared.summary}？`)) {
        delete state.outputs[resourceId];
        button.disabled = false;
        renderView();
        return;
      }
      token = prepared.confirm_token;
    }
    const data = await api(url, { method: "POST", body: JSON.stringify(payload(token)) });
    const lines = [
      data.ok ? "OK" : "FAILED",
      data.status ? `状态：${opStatusText(data.status)}` : "",
      data.op_id ? `操作 ID：${data.op_id}` : "",
      data.notice || "",
      data.error || "",
      data.output || "",
      data.stdout || "",
      data.stderr ? "STDERR: " + data.stderr : "",
      data.duration_ms !== undefined ? `(${data.duration_ms}ms)` : "",
    ].filter(Boolean);
    state.outputs[resourceId] = lines.join("\n");
    if (data.require_confirm) {
      state.outputs[resourceId] = `${data.error || "需要重新确认"}\n（可再次点击重试）`;
    }
  } catch (exc) {
    if (exc.message !== "unauthorized") state.outputs[resourceId] = "调用失败: " + exc.message;
  }
  button.disabled = false;
  renderView();
  if (state.operationsOpen) loadOperations();
}

/* ---------------------------------------------------------- 操作审计页 */

async function loadOperations() {
  const list = $("operations-list");
  try {
    const data = await api("/api/operations?limit=200");
    const ops = data.operations || [];
    if (!ops.length) {
      list.innerHTML = `<p class="tiny">还没有操作记录。写动作执行后会以操作 ID 记在这里。</p>`;
      return;
    }
    const rows = ops.slice().reverse().map((op) => {
      const status = op.phase === "accepted" ? "accepted" : (op.status || "unknown");
      return `<tr>
        <td class="tiny">${esc(op.ts || "-")}</td>
        <td><code class="tiny">${esc(op.op_id || "-")}</code></td>
        <td class="tiny">${esc(op.resource || "-")}</td>
        <td class="tiny">${esc(op.action || "-")}</td>
        <td><span class="badge badge--${opStatusTone(status)}"><span class="dot"></span>${esc(opStatusText(status))}</span></td>
        <td class="tiny">${esc(op.summary || "")}</td>
      </tr>`;
    }).join("");
    list.innerHTML = `<table class="table table--wide"><thead><tr>
      <th scope="col">时间</th><th scope="col">操作 ID</th><th scope="col">对象</th>
      <th scope="col">动作</th><th scope="col">状态</th><th scope="col">结果</th>
    </tr></thead><tbody>${rows}</tbody></table>`;
  } catch (exc) {
    if (exc.message !== "unauthorized") list.innerHTML = `<p class="tiny">${esc(exc.message)}</p>`;
  }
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
  state.operationsOpen = false;
  showLogin("");
});

$("nav").addEventListener("click", async (event) => {
  const button = event.target.closest(".nav__item");
  if (!button) return;
  if (button.dataset.settings) {
    state.settingsOpen = true;
    state.operationsOpen = false;
    renderNav();
    renderView();
    $("current-password").focus();
    return;
  }
  state.settingsOpen = false;
  state.operationsOpen = false;
  state.group = button.dataset.group;
  renderNav();
  await loadView(false).catch((exc) => { if (exc.message !== "unauthorized") $("cards").innerHTML = `<p class="tiny">${esc(exc.message)}</p>`; });
});

$("ops").addEventListener("click", () => {
  state.operationsOpen = !state.operationsOpen;
  if (state.operationsOpen) state.settingsOpen = false;
  renderView();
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
