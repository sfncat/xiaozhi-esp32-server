"use strict";

/* 数据页（R1.4）：IH 里现在有什么。左类型列表带条数，右条目表可筛，
   单条详情列全部字段 + 「哪些消费方能看」；fact 历史作为一个类目。
   「哪些推送规则会用到」在阶段 4（R4）后补。 */

window.CPAGES = window.CPAGES || {};
CPAGES.data = {
  async render(root) {
    const { esc, api, ihGet, badge, fmtTime } = window.H;
    const pageState = { kind: "", source: "", status: "active", q: "", offset: 0, limit: 50, facts: false };

    let consumers = [];
    let sourceNames = {};
    let kindNames = {};
    try {
      consumers = (await ihGet("consumers")).consumers || [];
    } catch (e) { consumers = []; }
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
    const sourceLabel = (id) => sourceNames[id] || id;
    const kindLabel = (id) => kindNames[id] || id;

    async function fetchPage() {
      const params = { limit: pageState.limit, offset: pageState.offset };
      if (pageState.kind) params.kind = pageState.kind;
      if (pageState.source) params.source = pageState.source;
      if (pageState.status) params.status = pageState.status;
      if (pageState.q) params.q = pageState.q;
      return ihGet("items", params);
    }

    async function fetchFacts() {
      return ihGet("facts", { limit: 50 });
    }

    function canSee(item) {
      const names = [];
      for (const c of consumers) {
        if (c.admin) { names.push(c.name); continue; }
        if ((c.kinds || []).includes(item.kind) && (c.sources || []).includes(item.source)) names.push(c.name);
      }
      return names;
    }

    function itemDetail(it) {
      const fields = [
        ["id", it.id], ["标题", it.title], ["摘要", it.summary], ["状态", it.status],
        ["来源", sourceLabel(it.source)], ["类型", kindLabel(it.kind)],
        ["开始", it.start_at], ["结束", it.end_at],
        ["发布", it.published_at], ["更新", it.updated_at], ["入库", it.observed_at],
        ["失效", it.expires_at], ["链接", it.url],
        ["标签", (it.tags || []).join("、")],
      ];
      const attrKeys = Object.keys(it.attributes || {});
      const attrRows = attrKeys.map((k) => ["attributes." + k, JSON.stringify(it.attributes[k])]);
      const seers = canSee(it);
      return `<pre class="log">${fields.concat(attrRows)
        .filter(([, v]) => v !== null && v !== undefined && v !== "")
        .map(([k, v]) => `${esc(k)}: ${esc(v)}`).join("\n")}</pre>
        <p class="tiny">哪些消费方能看：${seers.length ? seers.map(esc).join("、") : "（无）"} · 推送规则关联在阶段 4 后补</p>`;
    }

    function renderFacts(facts) {
      const rows = facts.map((f) => `
        <tr>
          <td class="tiny">${esc(f.ts)}</td>
          <td class="tiny">${esc(sourceLabel(f.source))}</td>
          <td class="tiny">${esc(f.type)}${f.level ? ` <span class="badge badge--${f.level === "P0" ? "bad" : "warn"}"><span class="dot"></span>${esc(f.level)}</span>` : ""}</td>
          <td class="tiny">${esc(f.key || "-")}</td>
          <td>${esc((f.payload || {}).title || f.id)}
            <details class="more"><summary class="tiny">明细</summary><pre class="log">${esc(JSON.stringify(f.payload || {}, null, 1))}</pre></details></td>
        </tr>`).join("");
      return `<div class="tablewrap"><table class="table table--wide">
        <thead><tr><th scope="col">时间</th><th scope="col">来源</th><th scope="col">类型</th><th scope="col">键</th><th scope="col">内容</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="5" class="tiny">（还没有 fact 事件）</td></tr>'}</tbody></table></div>
        <p class="tiny">fact 历史与普通条目分开记账（签认单契约）；只列最近 50 条。</p>`;
    }

    function renderItems(data) {
      const rows = (data.items || []).map((it) => `
        <tr>
          <td class="tiny">${esc(kindLabel(it.kind))}</td>
          <td><strong>${esc(it.title)}</strong>
            <details class="more"><summary class="tiny">详情（全部字段 + 可见消费方）</summary>${itemDetail(it)}</details></td>
          <td class="tiny"><span title="内部 ID: ${esc(it.source)}">${esc(sourceLabel(it.source))}</span></td>
          <td>${badge(it.status)}</td>
          <td class="tiny">${esc(fmtTime(it.updated_at))}</td>
        </tr>`).join("");
      const from = data.total ? data.offset + 1 : 0;
      const to = Math.min(data.offset + data.limit, data.total);
      return `
        <div class="tablewrap"><table class="table table--wide">
          <thead><tr><th scope="col">类型</th><th scope="col">条目</th><th scope="col">来源</th><th scope="col">状态</th><th scope="col">更新</th></tr></thead>
          <tbody>${rows || '<tr><td colspan="5" class="tiny">（没有匹配的条目）</td></tr>'}</tbody>
        </table></div>
        <div class="pager">
          <span class="tiny">共 ${data.total} 条${data.total ? `，当前 ${from}–${to}` : ""}</span>
          <button type="button" class="btn btn--sm" data-nav="prev" ${data.offset <= 0 ? "disabled" : ""}>上一页</button>
          <button type="button" class="btn btn--sm" data-nav="next" ${to >= data.total ? "disabled" : ""}>下一页</button>
        </div>`;
    }

    function renderLayout(data, bodyHtml) {
      const kindChips = [
        `<button type="button" class="chip${!pageState.kind && !pageState.facts ? " is-active" : ""}" data-kind="">全部</button>`,
        ...(data.kind_counts || []).map((k) =>
          `<button type="button" class="chip${pageState.kind === k.kind && !pageState.facts ? " is-active" : ""}" data-kind="${esc(k.kind)}">${esc(k.display_name)} <span class="tiny">${k.active}</span></button>`),
        `<button type="button" class="chip${pageState.facts ? " is-active" : ""}" data-kind="__facts__">fact 事件</button>`,
      ].join("");
      root.innerHTML = `
        <div class="data-layout">
          <aside class="data-side"><h4 class="tiny">类型</h4>${kindChips}</aside>
          <div class="data-main">
            <div class="filterbar">
              <input id="data-q" type="search" placeholder="搜标题 / 摘要" value="${esc(pageState.q)}">
              <select id="data-status">
                ${["active", "tombstone", "expired", "cancelled"].map((s) =>
                  `<option value="${s}"${pageState.status === s ? " selected" : ""}>${s === "active" ? "有效" : s === "tombstone" ? "已下架" : s === "expired" ? "已过期" : "已取消"}</option>`).join("")}
              </select>
              <button type="button" class="btn btn--sm" id="data-go">筛选</button>
            </div>
            <div id="data-body">${bodyHtml}</div>
          </div>
        </div>`;
    }

    async function refresh() {
      if (pageState.facts) {
        const data = await fetchFacts();
        renderLayout({}, renderFacts(data.facts || []));
        $("stamp").textContent = data.server_time ? `数据 ${data.server_time.slice(11, 19)}` : "";
      } else {
        const data = await fetchPage();
        renderLayout(data, renderItems(data));
        $("stamp").textContent = data.server_time ? `数据 ${data.server_time.slice(11, 19)}` : "";
      }
      wireEvents();
    }

    function wireEvents() {
      root.querySelectorAll(".chip").forEach((chip) => {
        chip.addEventListener("click", () => {
          const k = chip.dataset.kind;
          if (k === "__facts__") {
            pageState.facts = true; pageState.kind = ""; pageState.offset = 0;
          } else {
            pageState.facts = false; pageState.kind = k; pageState.offset = 0;
          }
          refresh().catch((exc) => { root.querySelector("#data-body").innerHTML = `<p class="tiny">${esc(exc.message)}</p>`; });
        });
      });
      const go = root.querySelector("#data-go");
      if (go) go.addEventListener("click", () => {
        pageState.q = root.querySelector("#data-q").value.trim();
        pageState.status = root.querySelector("#data-status").value;
        pageState.offset = 0;
        refresh().catch(() => {});
      });
      root.querySelectorAll("[data-nav]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (btn.dataset.nav === "prev") pageState.offset = Math.max(0, pageState.offset - pageState.limit);
          else pageState.offset += pageState.limit;
          refresh().catch(() => {});
        });
      });
    }

    await refresh();
  },
};
