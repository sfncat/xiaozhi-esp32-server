"use strict";

/* 接入页（R1.4）：信息源表——名称（可编辑别名）、类型、进法、状态与最近成功、条目数。 */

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
    const { esc, api, ihGet, badge, fmtTime, fmtAgo } = window.H;
    let flash = "";
    let lastData = { sources: [] };

    function startRename(td, s) {
      td.innerHTML = `
        <input data-rename-input maxlength="40" value="${esc(s.display_name || "")}"
               placeholder="显示名称（留空=用内部 ID）" style="width:12em">
        <button type="button" class="btn btn--sm btn--primary" data-rename-save>保存</button>
        <button type="button" class="btn btn--sm" data-rename-cancel>取消</button>
        <div class="tiny">内部 ID：<code>${esc(s.id)}</code> · ${esc(s.kind_display)}；留空=清空别名</div>`;
      const input = td.querySelector("[data-rename-input]");
      input.focus();
      input.select();
      const save = async () => {
        const value = input.value.trim();
        try {
          const res = await api("/api/ih/sources/" + encodeURIComponent(s.id), {
            method: "PATCH",
            body: JSON.stringify({ display_name: value }),
          });
          const changes = (res || {}).changes || {};
          const shown = ((res || {}).source || {}).display_name || value || s.id;
          flash = Object.keys(changes).length
            ? `已保存：${shown}（${s.id}）`
            : "无变化";
          await draw();
        } catch (e) {
          window.alert("保存失败：" + (e.message || e));
        }
      };
      td.querySelector("[data-rename-cancel]").addEventListener("click", () => {
        draw().catch((e) => window.alert("刷新失败：" + (e.message || e)));
      });
      td.querySelector("[data-rename-save]").addEventListener("click", save);
      input.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") save();
        if (ev.key === "Escape") draw().catch(() => {});
      });
    }

    async function draw() {
      const data = await ihGet("summary");
      lastData = data;
      $("stamp").textContent = data.server_time ? `数据 ${data.server_time.slice(11, 19)}` : "";
      const rows = (data.sources || []).map((s) => `
        <tr>
          <td><strong>${esc(s.display_name || s.id)}</strong>
              <button type="button" class="btn btn--sm" data-rename="${esc(s.id)}">改名称</button>
              <br><span class="tiny"><code>${esc(s.id)}</code> · ${esc(s.kind_display)}</span></td>
          <td class="tiny">${esc(CONNECTOR_LABEL[s.connector] || s.connector || "-")}
              ${s.enabled ? "" : '<br><span class="badge badge--muted"><span class="dot"></span>停用</span>'}</td>
          <td>${badge(s.state)}<br><span class="tiny">${esc(s.last_success_at ? fmtTime(s.last_success_at) : "从未成功")}${s.age_s !== null && s.age_s !== undefined ? ` · ${esc(fmtAgo(s.last_success_at, data.server_time))}` : ""}</span></td>
          <td>${s.counts.active} <span class="tiny">/ ${s.counts.total}</span></td>
          <td class="tiny">${s.poll_every_s ? `${Math.round(s.poll_every_s / 60)} 分钟` : "-"}</td>
          <td class="tiny">${esc(s.last_error || s.health_note || "")}</td>
        </tr>`).join("");
      root.innerHTML = `
        ${flash ? `<p class="tiny" role="status">${esc(flash)}</p>` : ""}
        <div class="tablewrap"><table class="table table--wide">
          <thead><tr>
            <th scope="col">信息源</th><th scope="col">进法</th><th scope="col">状态与最近成功</th>
            <th scope="col">条目（有效/全部）</th><th scope="col">周期</th><th scope="col">备注</th>
          </tr></thead>
          <tbody>${rows || '<tr><td colspan="6" class="tiny">（无信息源）</td></tr>'}</tbody>
        </table></div>
        <p class="tiny">「改名称」只改展示用的别名（留空恢复内部 ID），保存后本页与取用/数据/流水/总览立即显示新名称；
          内部 ID 不变，不影响同步、令牌与消费方配置。「添加信息源 / 立即同步」在阶段 2 上线；fact 事件的历史在「数据」页查看。</p>`;
      root.querySelectorAll("[data-rename]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const src = (lastData.sources || []).find((s) => s.id === btn.dataset.rename);
          if (src) startRename(btn.closest("td"), src);
        });
      });
    }

    await draw();
  },
};
