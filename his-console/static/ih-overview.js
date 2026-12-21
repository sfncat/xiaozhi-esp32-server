"use strict";

/* 总览页（R1.4）：一条流水线看整条信息流健康度；有问题的置顶。 */

window.CPAGES = window.CPAGES || {};
CPAGES.overview = {
  async render(root, ctx) {
    const { esc, ihGet, badge } = window.H;
    const data = await ihGet("summary");
    $("stamp").textContent = data.server_time ? `数据 ${data.server_time.slice(11, 19)}` : "";

    const srcOk = data.sources.filter((s) => s.state === "ok").length;
    const srcStale = data.sources.filter((s) => s.state === "stale").length;
    const srcBad = data.sources.filter((s) => s.state === "error" || s.state === "never_synced").length;
    const dt = data.deliveries_today || {};
    const problems = data.problems || [];

    const kindsChips = (data.kind_counts || []).map((k) =>
      `<span class="pill">${esc(k.display_name)} ${k.active}</span>`).join(" ") || '<span class="tiny">（无条目）</span>';

    const problemHtml = problems.length ? `
      <section class="blk blk--problem">
        <h4>需要关注（${problems.length}）</h4>
        <ul class="problem-list">${problems.map((p) => `
          <li>${badge(p.state)} <code title="范围: ${esc(p.scope)}">${esc(p.display_name || p.scope)}</code> <span>${esc(p.message)}</span></li>`).join("")}</ul>
      </section>` : "";

    root.innerHTML = `
      ${problemHtml}
      <section class="pipeline">
        <div class="pipe-box">
          <h4>信息源</h4>
          <strong>${data.sources.length}</strong>
          <p class="tiny">正常 ${srcOk} · 陈旧 ${srcStale} · 出错 ${srcBad}</p>
        </div>
        <div class="pipe-arrow">${esc("→")}</div>
        <div class="pipe-box">
          <h4>库内条目</h4>
          <strong>${data.items.active}</strong>
          <p class="tiny">共 ${data.items.total} 条（含下架/过期）</p>
        </div>
        <div class="pipe-arrow">${esc("→")}</div>
        <div class="pipe-box">
          <h4>消费方</h4>
          <strong>${data.consumers.count}</strong>
          <p class="tiny">管理 ${data.consumers.admin} 个 · 令牌 ${(data.tokens || {}).active || 0} 枚有效</p>
        </div>
        <div class="pipe-arrow">${esc("→")}</div>
        <div class="pipe-box">
          <h4>今日发送</h4>
          <strong>${(dt.sent || 0) + (dt.dedup || 0)}</strong>
          <p class="tiny">成功 ${dt.sent || 0} · 失败 ${dt.failed || 0} · 去重 ${dt.dedup || 0}${dt.note ? ` · ${esc(dt.note)}` : ""}</p>
        </div>
      </section>
      <section class="blk">
        <h4>按类型条目数</h4>
        <p>${kindsChips}</p>
      </section>
      <p class="tiny">数据来自 IH 管理接口（本机回环转调）；条目详情见「数据」页，来源健康见「接入」页。</p>`;
  },
};
