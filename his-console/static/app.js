"use strict";

const state = { tab: "overview", cache: {} };

function esc(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function badge(stateValue) {
  const map = {
    ok: "ok", open: "ok", present: "ok",
    error: "bad", disabled: "muted", unsupported: "warn",
  };
  const cls = map[stateValue] || "muted";
  return `<span class="badge ${cls}">${esc(stateValue || "unknown")}</span>`;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (response.status === 401) {
    showLogin("会话已过期，请重新登录");
    throw new Error("unauthorized");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function showLogin(message) {
  document.getElementById("app").classList.add("hidden");
  document.getElementById("login").classList.remove("hidden");
  document.getElementById("login-error").textContent = message || "";
}

function showApp() {
  document.getElementById("login").classList.add("hidden");
  document.getElementById("app").classList.remove("hidden");
}

function pre(text) {
  return `<pre class="output">${esc(text || "(空)")}</pre>`;
}

function renderOverview(data) {
  const subs = data.subscriptions || [];
  const pushes = data.pushers || [];
  const cards = `
    <div class="cards">
      <div class="card"><span>已沉淀事件</span><strong>${esc(data.events_total)}</strong><small>来自各源本地文件</small></div>
      <div class="card"><span>插件工具</span><strong>${esc(data.plugin_count)}</strong><small>按名称排序</small></div>
      <div class="card"><span>端口可达</span><strong>${esc(data.port_summary.open)}/${esc(data.port_summary.total)}</strong><small>TCP 探测</small></div>
      <div class="card"><span>范围</span><strong class="small">${esc(data.scope)}</strong><small>不建统一事件库</small></div>
    </div>`;
  const subRows = subs.map((s) => `<tr>
    <td>${esc(s.name)}</td><td>${badge(s.state)}</td>
    <td>${esc(s.event_count === null ? "-" : s.event_count)}</td>
    <td>${esc(Object.values(s.cursors || {}).map((c) => c.seq).join(", ") || "-")}</td>
    <td class="muted">${esc(s.detail)}</td></tr>`).join("");
  const pushRows = pushes.map((p) => `<tr>
    <td>${esc(p.name)}</td><td>${badge(p.state)}</td>
    <td>${esc(p.kind)}</td><td class="muted">${esc(p.detail)}</td></tr>`).join("");
  document.getElementById("tab-overview").innerHTML = cards + `
    <h2>订阅状态</h2>
    <table><thead><tr><th>来源</th><th>状态</th><th>事件数</th><th>游标 seq</th><th>说明</th></tr></thead>
      <tbody>${subRows || "<tr><td colspan=5 class=muted>未配置订阅</td></tr>"}</tbody></table>
    <h2>推送规则</h2>
    <table><thead><tr><th>规则</th><th>状态</th><th>类型</th><th>说明</th></tr></thead>
      <tbody>${pushRows || "<tr><td colspan=4 class=muted>未配置推送</td></tr>"}</tbody></table>`;
}

function renderSubscriptions(data) {
  const rows = (data.items || []).map((s) => `
    <article class="item">
      <div class="item-head">
        <h3>${esc(s.name)} <span class="muted">[${esc(s.id)}]</span></h3>
        ${badge(s.enabled ? s.state : "disabled")}
      </div>
      <p class="muted">${esc(s.detail)} · 事件 ${esc(s.event_count === null ? "-" : s.event_count)}</p>
      ${s.preview ? `<button class="preview" data-kind="sub" data-id="${esc(s.id)}">dry-run 试跑</button>` : ""}
      <details><summary>游标 / 事件 / 审计</summary>
        <h4>游标</h4>${pre(JSON.stringify(s.cursors, null, 2))}
        <h4>最近事件</h4>${pre((s.events_tail || []).join("\n"))}
        <h4>最近审计</h4>${pre((s.audit_tail || []).join("\n"))}
      </details>
    </article>`).join("");
  document.getElementById("tab-subscriptions").innerHTML = rows +
    `<h3>试跑输出</h3><div id="preview-out">${pre("点击上方 dry-run 按钮查看输出")}</div>`;
}

function renderPushes(data) {
  const rows = (data.items || []).map((p) => `
    <article class="item">
      <div class="item-head"><h3>${esc(p.name)} <span class="muted">[${esc(p.id)}]</span></h3>${badge(p.enabled ? p.state : "disabled")}</div>
      <p class="muted">${esc(p.detail)}</p>
      ${p.preview_url ? `<p class="muted">试跑 URL：<code>${esc(p.preview_url)}</code></p>` : ""}
      <button class="preview" data-kind="push" data-id="${esc(p.id)}">dry-run 预览</button>
      <details><summary>最近日志</summary>${pre((p.log_tail || []).join("\n"))}</details>
    </article>`).join("");
  document.getElementById("tab-pushes").innerHTML = rows +
    `<p class="warn-note">一期只做预览。真实推送需要二次确认与审计，尚未开放。</p>
     <h3>预览输出</h3><div id="preview-out">${pre("点击上方 dry-run 按钮查看输出")}</div>`;
}

function renderAccess(data) {
  const mcp = data.mcp || {};
  const catalog = data.catalog || {};
  const disabled = data.disabled_tools || {};
  const pluginNames = (data.plugins.names || []).slice(0, 60);
  document.getElementById("tab-access").innerHTML = `
    <div class="cards">
      <div class="card"><span>插件工具</span><strong>${esc(data.plugins.count)}</strong><small>${esc(data.plugins.note)}</small></div>
      <div class="card"><span>MCP 服务</span><strong>${esc((mcp.servers || []).length)}</strong><small>${esc(mcp.error || "配置已读取")}</small></div>
      <div class="card"><span>共享目录</span><strong>${esc(catalog.ok ? "可达" : (catalog.configured ? "不可达" : "未配置"))}</strong><small>${esc(catalog.detail)}</small></div>
    </div>
    <h2>插件工具名单</h2>${pre(pluginNames.join("\n") + (data.plugins.count > 60 ? "\n..." : ""))}
    <h2>MCP 服务</h2>${pre((mcp.servers || []).map((s) => `${s.name}  ${s.transport}`).join("\n"))}
    <h2>禁用工具</h2>${pre(disabled.available ? JSON.stringify(disabled.servers, null, 2) : (disabled.note || "未配置"))}
    <h2>端口探测</h2>
    <table><thead><tr><th>服务</th><th>地址</th><th>状态</th></tr></thead><tbody>
      ${(data.ports || []).map((p) => `<tr><td>${esc(p.name)}</td><td><code>${esc(p.endpoint)}</code></td><td>${badge(p.open ? "open" : "error")}</td></tr>`).join("")}
    </tbody></table>
    <h2>凭据存在性（不显示值）</h2>
    <table><thead><tr><th>环境变量</th><th>状态</th></tr></thead><tbody>
      ${(data.credentials || []).map((c) => `<tr><td><code>${esc(c.name)}</code></td><td>${badge(c.present ? "present" : "error")}</td></tr>`).join("")}
    </tbody></table>`;
}

function renderAudit(data) {
  const blocks = (data.items || []).map((item) => `
    <article class="item">
      <div class="item-head"><h3>${esc(item.name)}</h3><span class="muted">${esc(item.path)}</span></div>
      ${pre((item.lines || []).join("\n"))}
    </article>`).join("");
  document.getElementById("tab-audit").innerHTML = blocks || `<p class="muted">未配置审计文件</p>`;
}

async function loadTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tab-panel").forEach((el) => el.classList.remove("active"));
  document.getElementById("tab-" + tab).classList.add("active");
  document.querySelectorAll("nav .tab").forEach((el) => el.classList.toggle("active", el.dataset.tab === tab));

  const endpoints = {
    overview: "/api/overview",
    subscriptions: "/api/subscriptions",
    pushes: "/api/pushes",
    access: "/api/access",
    audit: "/api/audit?limit=80",
  };
  const renderers = {
    overview: renderOverview,
    subscriptions: renderSubscriptions,
    pushes: renderPushes,
    access: renderAccess,
    audit: renderAudit,
  };
  try {
    const data = await api(endpoints[tab]);
    state.cache[tab] = data;
    renderers[tab](data);
  } catch (exc) {
    if (exc.message !== "unauthorized") {
      document.getElementById("tab-" + tab).innerHTML = `<p class="error">${esc(exc.message)}</p>`;
    }
  }
}

async function runPreview(kind, id) {
  const out = document.getElementById("preview-out");
  if (!out) return;
  out.innerHTML = pre("正在试跑（只读）...");
  try {
    const path = kind === "sub"
      ? `/api/subscriptions/${encodeURIComponent(id)}/preview`
      : `/api/pushes/${encodeURIComponent(id)}/preview`;
    const data = await api(path, { method: "POST", body: "{}" });
    const text = [
      data.notice || "",
      data.error || "",
      data.url ? "URL: " + data.url : "",
      data.stdout || data.body || "",
      data.stderr ? "STDERR: " + data.stderr : "",
    ].filter(Boolean).join("\n");
    out.innerHTML = pre(text);
  } catch (exc) {
    if (exc.message !== "unauthorized") out.innerHTML = pre("试跑失败: " + exc.message);
  }
}

document.getElementById("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const password = document.getElementById("password").value;
  try {
    await api("/api/login", { method: "POST", body: JSON.stringify({ password }) });
    document.getElementById("password").value = "";
    showApp();
    loadTab("overview");
  } catch (exc) {
    document.getElementById("login-error").textContent = exc.message;
  }
});

document.getElementById("logout").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST", body: "{}" }).catch(() => {});
  showLogin("");
});

document.querySelectorAll("nav .tab").forEach((button) => {
  button.addEventListener("click", () => loadTab(button.dataset.tab));
});

document.addEventListener("click", (event) => {
  const button = event.target.closest("button.preview");
  if (button) runPreview(button.dataset.kind, button.dataset.id);
});

(async function init() {
  try {
    const session = await api("/api/session");
    document.getElementById("scope-note").textContent = session.env_ready ? "已登录" : "登录未配置";
    if (session.authenticated) {
      showApp();
      loadTab("overview");
    } else {
      showLogin(session.env_ready ? "" : "请先在服务端配置登录环境变量");
    }
  } catch (exc) {
    showLogin(exc.message);
  }
})();
