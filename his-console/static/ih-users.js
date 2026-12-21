"use strict";

/* 取用页（R1.4）：消费方表——权限、可看类型/来源、令牌来源、最近使用。
   签发 / 吊销按钮在阶段 2（R2.4）点亮；本页只读。 */

window.CPAGES = window.CPAGES || {};
CPAGES.users = {
  async render(root) {
    const { esc, ihGet, fmtTime } = window.H;
    const data = await ihGet("consumers");
    $("stamp").textContent = "";
    const rows = (data.consumers || []).map((c) => {
      const issued = c.issued_tokens || [];
      const active = issued.filter((t) => !t.revoked_at);
      const lastUsed = issued.map((t) => t.last_used_at).filter(Boolean).sort().pop();
      const tokenSource = c.token_source === "env"
        ? `环境变量 <code>${esc(c.token_env || "")}</code>`
        : c.token_source === "issued"
          ? `页面签发 ${active.length} 枚有效`
          : c.token_source === "both"
            ? `环境变量 <code>${esc(c.token_env || "")}</code> + 页面签发 ${active.length} 枚有效`
            : "（未配置令牌）";
      const issuedList = issued.length ? `
        <details class="more"><summary class="tiny">签发记录 ${issued.length} 条</summary>
          <ul class="tiny">${issued.map((t) => `<li>#${t.id} <code>${esc(t.token_prefix)}…</code>
            ${t.scope === "write" ? "（写）" : ""}
            ${t.revoked_at ? `已吊销（${esc(fmtTime(t.revoked_at))}）` : "有效"}
            ${t.last_used_at ? ` · 最近使用 ${esc(fmtTime(t.last_used_at))}` : ""}</li>`).join("")}</ul>
        </details>` : "";
      const writeRoutes = (c.allow_write || []).length
        ? c.allow_write.map(esc).join("、")
        : "—（只读）";
      return `<tr>
        <td><strong>${esc(c.name)}</strong>${c.admin ? ' <span class="badge badge--ok"><span class="dot"></span>管理</span>' : ""}</td>
        <td class="tiny">${(c.kinds || []).length ? c.kinds.map(esc).join("、") : "全部类型"}</td>
        <td class="tiny">${(c.sources || []).length ? c.sources.map(esc).join("、") : "全部来源"}</td>
        <td class="tiny">${writeRoutes}</td>
        <td class="tiny">${tokenSource}${issuedList}</td>
        <td class="tiny">${lastUsed ? esc(fmtTime(lastUsed)) : "-"}</td>
      </tr>`;
    }).join("");
    root.innerHTML = `
      <div class="tablewrap"><table class="table table--wide">
        <thead><tr>
          <th scope="col">消费方</th><th scope="col">可看类型</th><th scope="col">可看来源</th>
          <th scope="col">可写路由</th><th scope="col">令牌来源</th><th scope="col">最近使用</th>
        </tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
      <p class="tiny">
        写控制已收进 InfoHub（2026-12-20）：写调用需 write scope 令牌 + 本页「可写路由」双重授权；
        新建消费方、签发 / 吊销令牌在阶段 2 上线（届时明文只显示一次）；
        已登记消费方（HomeBrief）的收窄保存会被接口拒绝。
      </p>`;
  },
};
