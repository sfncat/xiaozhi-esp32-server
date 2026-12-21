"use strict";

/* HISC 外壳（重构阶段 1 / R1.3）：
   - 登录 / 会话、导航、hash 路由、api 封装、操作审计面板、设置页 —— 都在这里；
   - 信息中心六页（总览/接入/数据/取用/推送/流水）各自一个 ih-*.js 文件，
     通过 window.CPAGES 注册，本外壳只负责调度；
   - 「运维」页 = 旧通用卡片渲染器全量保留（21 kind / 27 资源不认识任何具体业务），
     分组以页内子标签切换（巡检 / 运行 / 订阅 / 流水 / 通知出口 / 插件与端口 / 凭据）。
   仍是无依赖原生 JS，无构建。 */

const state = {
  schema: null,
  view: null,
  page: "overview",       // 当前路由
  opsGroup: null,         // 运维页当前分组
  filter: "",
  outputs: {},
  settingsOpen: false,
  operationsOpen: false,
};

const $ = (id) => document.getElementById(id);

/* ------------------------------------------------------------ 公共工具（页面文件经 window.H 使用） */

function esc(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function icon(name) {
  return `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

function fmtTime(iso) {
  if (!iso) return "-";
  return String(iso).slice(11, 19);
}
function fmtDay(iso) {
  if (!iso) return "-";
  return String(iso).slice(0, 10);
}
function fmtAgo(iso, nowIso) {
  if (!iso) return "-";
  const t = Date.parse(iso);
  const base = nowIso ? Date.parse(nowIso) : Date.now();
  if (Number.isNaN(t) || Number.isNaN(base)) return "-";
  const s = Math.max(0, Math.round((base - t) / 1000));
  if (s < 60) return `${s}秒前`;
  if (s < 3600) return `${Math.round(s / 60)}分钟前`;
  if (s < 86400) return `${Math.round(s / 3600)}小时前`;
  return `${Math.round(s / 86400)}天前`;
}

const STATE_TEXT = { ok: "正常", warn: "告警", bad: "异常", error: "错误", disabled: "停用", muted: "未知", stale: "陈旧", never_synced: "未同步",
  active: "有效", tombstone: "已下架", expired: "已过期", cancelled: "已取消" };
function badge(value) {
  const known = STATE_TEXT[value] ? value : "muted";
  const tone = (known === "stale" || known === "never_synced" || known === "expired") ? "warn"
    : known === "active" ? "ok"
    : (known === "tombstone" || known === "cancelled") ? "muted"
    : known;
  return `<span class="badge badge--${tone}"><span class="dot"></span>${esc(STATE_TEXT[known])}</span>`;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (response.status === 401) { showLogin("会话已过期，请重新登录"); throw new Error("unauthorized"); }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const err = data && data.error;
    const message = typeof err === "string" ? err
      : (err && (err.message || err.code)) || `HTTP ${response.status}`;
    throw new Error(message);
  }
  return data;
}

/* IH 信息流数据（R1.2 转调层）：/api/ih/<name>；IH 的业务错误对象转成异常 */
async function ihGet(name, params) {
  const query = new URLSearchParams(params || {});
  const suffix = query.toString() ? `?${query}` : "";
  const data = await api(`/api/ih/${name}${suffix}`);
  if (data && data.ok === false && data.error) throw new Error(data.error.message || data.error.code);
  return data;
}

window.H = { esc, icon, api, ihGet, badge, fmtTime, fmtDay, fmtAgo };
window.CPAGES = {};

function showLogin(message) {
  $("app").classList.add("hidden");
  $("login").classList.remove("hidden");
  $("login-error").textContent = message || "";
  $("password").focus();
}

function showApp() {
  $("login").classList.add("hidden");
  $("app").classList.remove("hidden");
}

/* ------------------------------------------------------------------- 路由 */

const PAGE_TITLES = {
  overview: ["总览", "整条信息流现在健康吗"],
  sources: ["接入", "有哪些信息源，各自好不好"],
  data: ["数据", "IH 里现在有什么"],
  users: ["取用", "谁在取信息，能取什么"],
  push: ["推送", "什么会推出去，推成没成"],
  flow: ["流水", "进来了什么、发了什么、谁改了什么"],
  ops: ["运维", "服务和机器本身（通用巡检卡片）"],
  settings: ["设置", "管理口令与系统选项"],
};

function routeFromHash() {
  const name = (location.hash || "").replace(/^#\/?/, "");
  return PAGE_TITLES[name] ? name : "overview";
}

function renderNav() {
  document.querySelectorAll("#nav .nav__item").forEach((btn) => {
    const active = btn.dataset.page === state.page;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-current", active ? "page" : "false");
  });
}

async function activatePage(refresh) {
  const page = state.page;
  const [title, note] = PAGE_TITLES[page];
  $("view-title").textContent = title;
  $("view-note").textContent = note;
  renderNav();
  const isOps = page === "ops";
  const isSettings = page === "settings";
  $("ops-root").classList.toggle("hidden", !isOps);
  $("search-box").classList.toggle("hidden", !isOps);
  $("settings-panel").classList.toggle("hidden", !isSettings);
  // 操作审计面板是浮层：打开时不被路由切换顶掉
  if (!isOps && !isSettings) $("page-root").classList.remove("hidden");
  if (isSettings) {
    $("page-root").classList.add("hidden");
    $("page-root").innerHTML = "";
    return;
  }
  if (isOps) {
    $("page-root").innerHTML = "";
    await renderOpsPage(refresh);
    return;
  }
  const renderer = window.CPAGES[page];
  const root = $("page-root");
  root.classList.remove("hidden");
  root.innerHTML = `<p class="tiny">加载中…</p>`;
  try {
    await renderer.render(root, { refresh: !!refresh });
  } catch (exc) {
    if (exc.message !== "unauthorized") {
      root.innerHTML = `<div class="banner banner--warn">加载失败：${esc(exc.message)}</div>`;
    }
  }
}

function go(page) {
  if (!PAGE_TITLES[page]) return;
  if (state.page === page) return;
  state.page = page;
  location.hash = "/" + page;  // hashchange 只服务前进/后退与直达链接；这里自己激活，别等事件
  activatePage(false).catch(() => {});
}

window.addEventListener("hashchange", () => {
  const page = routeFromHash();
  if (page !== state.page) {
    state.page = page;
    activatePage(false).catch(() => {});
  }
});

/* ------------------------------------------------------------ 运维页（旧渲染器全量保留） */

function renderOpsTabs() {
  const groups = state.schema.groups || [];
  $("ops-tabs").innerHTML = groups.map((group) => `
    <button type="button" class="subtab${group.id === state.opsGroup ? " is-active" : ""}"
            data-group="${esc(group.id)}">${esc(group.name)}
      <span class="tiny">${esc(group.count)}</span></button>`).join("");
}

function groupById(id) {
  return (state.schema.groups || []).find((g) => g.id === id) || null;
}

async function loadView(refresh) {
  const group = groupById(state.opsGroup);
  const aggregate = !group || group.kind === "summary";
  const query = new URLSearchParams();
  if (!aggregate) query.set("group", group.id);
  if (refresh) query.set("refresh", "1");
  const data = await api("/api/view?" + query.toString());
  state.view = data;
  renderView();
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
      const dirBadge = send ? "发出" : "收到";
      return `<details class="tl-item ${send ? "tl-send" : "tl-recv"}">
        <summary class="tl-head">
          <span class="tl-badge">${dirBadge}</span>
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
      ${badge(resource.state)}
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
      ${badge(resource.state)}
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
      <td>${badge(r.state)}</td>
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
  const opsPanel = state.operationsOpen;
  const overlay = settings || opsPanel;
  $("settings-panel").classList.toggle("hidden", !settings);
  $("operations-panel").classList.toggle("hidden", !opsPanel);
  $("kpis").classList.toggle("hidden", overlay);
  $("cards").classList.toggle("hidden", overlay);
  $("empty").classList.toggle("hidden", overlay || (state.view.resources || []).filter(matchFilter).length > 0);
  $("config-health").classList.toggle("hidden", overlay || !((state.schema && state.schema.errors) || []).length);
  $("ops").setAttribute("aria-pressed", opsPanel ? "true" : "false");
  if (settings) { $("view-title").textContent = "设置"; return; }
  if (opsPanel) {
    $("view-title").textContent = "操作审计";
    $("view-note").textContent = "写动作的意图 / 结果追踪（操作 ID）";
    loadOperations();
    return;
  }
  const group = groupById(state.opsGroup);
  renderKpis();
  const resources = (state.view.resources || []).filter(matchFilter);
  $("empty").classList.toggle("hidden", resources.length > 0);
  const narrow = window.matchMedia("(max-width: 700px)").matches;
  if ((!group || group.kind === "summary") && !narrow) {
    $("cards").className = "cards cards--wide";
    $("cards").innerHTML = renderSummaryTable();
  } else if (group && group.kind === "full") {
    $("cards").className = "cards cards--wide";
    $("cards").innerHTML = resources.map(renderFullCard).join("");
  } else {
    $("cards").className = "cards";
    $("cards").innerHTML = resources.map(renderCard).join("");
  }
}

async function renderOpsPage(refresh) {
  renderOpsTabs();
  renderConfigHealth();
  if (!state.opsGroup) state.opsGroup = (state.schema.groups[0] || {}).id || null;
  renderOpsTabs();
  await loadView(false);
}

/* ----------------------------------------------------------------- actions */

async function runAction(button) {
  const resourceId = button.dataset.resource;
  const actionId = button.dataset.action;
  const needsConfirm = button.dataset.confirm === "1" || button.dataset.readonly === "0";
  button.disabled = true;
  state.outputs[resourceId] = "执行中…";
  renderView();
  const url = `/api/action/${encodeURIComponent(resourceId)}/${encodeURIComponent(actionId)}`;
  try {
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

/* ---------------------------------------------------------- 操作审计浮层 */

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
  state.opsGroup = (state.schema.groups[0] || {}).id || null;
  $("brand-title").textContent = state.schema.title || "HIS 管理控制台";
  $("brand-sub").textContent = state.schema.subtitle || "";
  document.title = state.schema.title || "HIS 管理控制台";
  state.page = routeFromHash();
  await activatePage(false);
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
  state.schema = null; state.view = null; state.outputs = {};
  state.settingsOpen = false; state.operationsOpen = false;
  showLogin("");
});

$("nav").addEventListener("click", (event) => {
  const button = event.target.closest(".nav__item");
  if (!button) return;
  go(button.dataset.page);
});

$("ops").addEventListener("click", () => {
  state.operationsOpen = !state.operationsOpen;
  renderView();
  if (state.operationsOpen) loadOperations();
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
  if (state.page === "ops") {
    await loadView(true).catch((exc) => { if (exc.message !== "unauthorized") $("stamp").textContent = exc.message; });
  } else {
    await activatePage(true).catch(() => {});
  }
});

$("filter").addEventListener("input", (event) => {
  state.filter = event.target.value.trim().toLowerCase();
  if (state.page === "ops" && state.view) renderView();
});

$("ops-tabs").addEventListener("click", async (event) => {
  const button = event.target.closest(".subtab");
  if (!button) return;
  state.opsGroup = button.dataset.group;
  renderOpsTabs();
  await loadView(false).catch((exc) => { if (exc.message !== "unauthorized") $("cards").innerHTML = `<p class="tiny">${esc(exc.message)}</p>`; });
});

$("cards").addEventListener("click", (event) => {
  const button = event.target.closest("button.act");
  if (button) runAction(button);
});

boot().catch((exc) => showLogin(exc.message));
