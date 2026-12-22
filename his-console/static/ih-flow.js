"use strict";

/* 流水页（R1.4）：整页时间线，三栏切换：进入（IH events）/ 发出（投递审计）/
   管理（HISC 操作审计）。每条写清「是什么 + 给谁 + 成没成」，同批聚合成「共 N 条」。 */

window.CPAGES = window.CPAGES || {};
CPAGES.flow = {
  async render(root) {
    const { esc, api, ihGet, fmtTime } = window.H;
    const flowState = { channel: "all", offset: 0, limit: 50 };
    const OP_CN = { created: "新增", updated: "更新", tombstone: "下架" };
    let sourceNames = {};
    let kindNames = {};
    try {
      const cfgResp = await ihGet("config");
      const cfg = (cfgResp && cfgResp.config) || {};
      sourceNames = Object.fromEntries(Object.entries(cfg.sources || {}).map(([id, s]) => [
        id, (s && s.display_name) || id,
      ]));
      kindNames = Object.fromEntries(Object.entries(cfg.kinds || {}).map(([id, k]) => [
        id, (k && k.display_name) || id,
      ]));
    } catch (e) { /* 取不到配置时回退内部 ID */ }
    const sourceLabel = (id, display) => display || sourceNames[id] || id;
    const kindLabel = (id) => kindNames[id] || id;

    /* 同批聚合：连续且同键的行折成一条「共 N 条」，展开看明细。 */
    function groupRows(rows, keyFn, labelFn, rowFn) {
      const groups = [];
      for (const row of rows) {
        const key = keyFn(row);
        if (groups.length && groups[groups.length - 1].key === key) {
          groups[groups.length - 1].rows.push(row);
        } else {
          groups.push({ key, rows: [row] });
        }
      }
      return groups.map((g) => {
        const n = g.rows.length;
        const label = labelFn(g.rows[0], n);
        const detail = g.rows.map(rowFn).join("\n");
        return `<details class="tl-item"><summary class="tl-head">
            <span class="tl-badge">${n} 条</span>
            <span class="tl-time">${esc(fmtTime(g.rows[0].ts || g.rows[0].observed_at))}</span>
            <span class="tl-summary">${label}</span>
          </summary><pre class="log tl-detail">${esc(detail)}</pre></details>`;
      }).join("");
    }

    function renderIn(rows) {
      return groupRows(
        rows,
        (r) => `${r.source}|${r.kind}|${r.op}`,
        (r, n) => `${esc(sourceLabel(r.source, r.source_display))} ${OP_CN[r.op] || esc(r.op)} 共 ${n} 条（${esc(kindLabel(r.kind))}）`,
        (r) => `${fmtTime(r.observed_at)} ${r.title ? r.title + " " : ""}[${r.item_id}]`,
      ) || '<p class="tiny">（没有进入流水）</p>';
    }

    function renderOut(rows) {
      const typeLabel = (r) => r.notice_type || "通知";
      return groupRows(
        rows,
        (r) => `${typeLabel(r)}|${r.result}|${r.status || ""}`,
        (r, n) => `发给 HomeBrief · ${esc(typeLabel(r))} 共 ${n} 张：${r.result === "ok" ? (r.status === "sent" ? "成功" : "已去重") : "失败"}${r.reason ? `（${esc(r.reason)}）` : ""}`,
        (r) => `${fmtTime(r.ts)} ${esc(typeLabel(r))} ${r.notice_id} → HB · ${r.result === "ok" ? "成功" : "失败"}${r.status ? `（${r.status}${r.channel ? "/" + r.channel : ""}）` : ""}`,
      ) || '<p class="tiny">（没有发出流水）</p>';
    }

    function renderManage(ops) {
      return groupRows(
        ops,
        (r) => `${r.resource}|${r.action}|${r.status || r.phase}`,
        (r, n) => `${esc(r.resource)} · ${esc(r.action)} 共 ${n} 次：${esc(r.status || r.phase)}`,
        (r) => `${fmtTime(r.ts)} ${r.op_id || "-"} ${r.summary || ""}`,
      ) || '<p class="tiny">（还没有管理操作）</p>';
    }

    async function fetchChannel(channel, offset) {
      if (channel === "manage") {
        const data = await api("/api/operations?limit=200");
        return { rows: (data.operations || []).slice().reverse(), total: (data.operations || []).length };
      }
      const ch = channel === "in" ? "in" : "out";
      const data = await ihGet("timeline", { channel: ch, limit: flowState.limit, offset });
      return { rows: (data[ch] || {}).rows || [], total: (data[ch] || {}).total || 0 };
    }

    async function refresh() {
      const parts = [];
      const channels = [
        ["in", "进入"], ["out", "发出"], ["manage", "管理"],
      ];
      if (flowState.channel === "all") {
        for (const [ch, label] of channels) {
          const { rows } = await fetchChannel(ch, 0);
          parts.push(`<section class="blk"><h4>${label}</h4><div class="tl">${
            ch === "in" ? renderIn(rows) : ch === "out" ? renderOut(rows) : renderManage(rows)}</div></section>`);
        }
      } else {
        const label = (channels.find(([ch]) => ch === flowState.channel) || [])[1];
        const { rows, total } = await fetchChannel(flowState.channel, flowState.offset);
        const from = total ? flowState.offset + 1 : 0;
        const to = Math.min(flowState.offset + flowState.limit, total);
        const bodyHtml = flowState.channel === "in" ? renderIn(rows)
          : flowState.channel === "out" ? renderOut(rows) : renderManage(rows);
        parts.push(`<section class="blk"><h4>${label}（共 ${total} 条）</h4><div class="tl">${bodyHtml}</div>
          <div class="pager">
            <button type="button" class="btn btn--sm" data-nav="prev" ${flowState.offset <= 0 ? "disabled" : ""}>上一页</button>
            <button type="button" class="btn btn--sm" data-nav="next" ${to >= total ? "disabled" : ""}>下一页</button>
          </div></section>`);
      }
      root.innerHTML = `
        <div class="subtabs">${channels.map(([ch, label]) =>
          `<button type="button" class="subtab${flowState.channel === ch ? " is-active" : ""}" data-channel="${ch}">${label}</button>`).join("")
        }<button type="button" class="subtab${flowState.channel === "all" ? " is-active" : ""}" data-channel="all">全部</button></div>
        ${parts.join("")}
        <p class="tiny">进入 = 条目写入 IH；发出 = 推送投递审计（给 HomeBrief）；管理 = 本管理台的写动作。 IH 里被保留期清掉的历史不再出现。</p>`;
      wireEvents();
    }

    function wireEvents() {
      root.querySelectorAll(".subtab").forEach((btn) => {
        btn.addEventListener("click", () => {
          flowState.channel = btn.dataset.channel;
          flowState.offset = 0;
          refresh().catch(() => {});
        });
      });
      root.querySelectorAll("[data-nav]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (btn.dataset.nav === "prev") flowState.offset = Math.max(0, flowState.offset - flowState.limit);
          else flowState.offset += flowState.limit;
          refresh().catch(() => {});
        });
      });
    }

    await refresh();
  },
};
