"use strict";

/* 接入页（R1.4）：信息源表——名称、类型、进法、状态与最近成功、条目数。 */

window.CPAGES = window.CPAGES || {};

const CONNECTOR_LABEL = {
  http_json: "IH 定时拉（JSON）",
  rss_atom: "IH 定时拉（RSS）",
  feishu_bitable: "IH 定时拉（飞书多维表）",
  feishu_docx_culture: "IH 定时拉（飞书文档）",
  feishu_docx_games: "IH 定时拉（飞书文档）",
  his_air_view: "IH 拉视图（阶段 3 改推送）",
  his_schedule_view: "IH 拉视图（阶段 3 改推送）",
  his_weather_view: "IH 拉视图（阶段 3 改推送）",
  push: "服务主动推",
};

CPAGES.sources = {
  async render(root) {
    const { esc, ihGet, badge, fmtTime, fmtAgo } = window.H;
    const data = await ihGet("summary");
    $("stamp").textContent = data.server_time ? `数据 ${data.server_time.slice(11, 19)}` : "";
    const rows = (data.sources || []).map((s) => `
      <tr>
        <td><strong>${esc(s.id)}</strong><br><span class="tiny">${esc(s.kind_display)}</span></td>
        <td class="tiny">${esc(CONNECTOR_LABEL[s.connector] || s.connector || "-")}
            ${s.enabled ? "" : '<br><span class="badge badge--muted"><span class="dot"></span>停用</span>'}</td>
        <td>${badge(s.state)}<br><span class="tiny">${esc(s.last_success_at ? fmtTime(s.last_success_at) : "从未成功")}${s.age_s !== null && s.age_s !== undefined ? ` · ${esc(fmtAgo(s.last_success_at, data.server_time))}` : ""}</span></td>
        <td>${s.counts.active} <span class="tiny">/ ${s.counts.total}</span></td>
        <td class="tiny">${s.poll_every_s ? `${Math.round(s.poll_every_s / 60)} 分钟` : "-"}</td>
        <td class="tiny">${esc(s.last_error || s.health_note || "")}</td>
      </tr>`).join("");
    root.innerHTML = `
      <div class="tablewrap"><table class="table table--wide">
        <thead><tr>
          <th scope="col">信息源</th><th scope="col">进法</th><th scope="col">状态与最近成功</th>
          <th scope="col">条目（有效/全部）</th><th scope="col">周期</th><th scope="col">备注</th>
        </tr></thead>
        <tbody>${rows || '<tr><td colspan="6" class="tiny">（无信息源）</td></tr>'}</tbody>
      </table></div>
      <p class="tiny">「添加信息源 / 立即同步」在阶段 2 上线；当前列表只读。fact 事件的历史在「数据」页查看。</p>`;
  },
};
