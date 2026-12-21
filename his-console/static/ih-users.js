/* 取用页（R1.4；R2.4 提前落地 2026-12-21）：消费方表——权限、可看类型/来源、可写路由、
   令牌来源、最近使用；签发（明文只显示一次）+ 编辑（label/scope，提权二次确认）+ 吊销。
   2026-12-21 增：信息源显示名称（接入页可编辑）在主体下拉、可看来源、源令牌列表里优先显示；
   写控制已收进 IH：写调用需 write scope 令牌 + 「可写路由」双重授权。 */
"use strict";

window.CPAGES = window.CPAGES || {};
CPAGES.users = {
  async render(root, ctx) {
    const { esc, api, ihGet, fmtTime } = window.H;
    root.innerHTML = `<p class="tiny">加载中…</p>`;
    let consumers = [];
    let sources = [];
    let kindNames = {};
    try {
      const [cons, cfgResp] = await Promise.all([ihGet("consumers"), ihGet("config")]);
      const cfg = (cfgResp && cfgResp.config) || {};
      consumers = cons.consumers || [];
      sources = Object.entries(cfg.sources || {}).map(([id, s]) => ({
        id,
        name: (s && s.display_name) || id,
      }));
      kindNames = Object.fromEntries(Object.entries(cfg.kinds || {}).map(([id, k]) => [
        id, (k && k.display_name) || id,
      ]));
    } catch (e) { /* 页面仍渲染已有数据 */ }

    const sourceLabel = (id) => {
      const hit = sources.find((s) => s.id === id);
      return hit ? hit.name : id;
    };
    const kindLabel = (id) => kindNames[id] || id;

    root.innerHTML = `
      <details class="more" id="issue-box" open>
        <summary>签发令牌（明文只显示一次）</summary>
        <div class="tiny" style="display:flex;gap:8px;flex-wrap:wrap;align-items:end">
          <label>主体<br>
            <select id="tk-type">
              <option value="consumer">消费方</option>
              <option value="source">信息源</option>
            </select>
            <select id="tk-subject"></select>
          </label>
          <label>权限<br>
            <select id="tk-scope"><option value="read">读（read）</option>
              <option value="write">写（write，仍受消费方可写路由收窄）</option></select>
          </label>
          <label>备注<br><input id="tk-label" maxlength="100" placeholder="用途，如：hb 待办写回"></label>
          <button id="tk-issue" class="btn">签发</button>
        </div>
        <div id="tk-plaintext" hidden style="margin-top:8px">
          <code id="tk-plaintext-value" style="user-select:all"></code>
          <p class="tiny">↑ 明文只显示这一次，关闭本页后无法找回；请立即保存。</p>
        </div>
        <p id="tk-msg" class="tiny" hidden></p>
      </details>
      <div class="tablewrap"><table class="table table--wide">
        <thead><tr>
          <th scope="col">消费方</th><th scope="col">可看类型</th><th scope="col">可看来源</th>
          <th scope="col">可写路由</th><th scope="col">令牌来源</th><th scope="col">最近使用</th>
        </tr></thead>
        <tbody id="tk-rows"></tbody>
      </table></div>
      <div id="tk-source-tokens"></div>
      <p class="tiny">
        写控制已收进 InfoHub（2026-12-20）：写调用需 write scope 令牌 + 本页「可写路由」双重授权；
        编辑可改备注与读写权限（明文不变、保存即生效；提到「写」属提权会再确认一次）；
        吊销立即生效（消费方下一次调用即 401）。换绑主体不支持——吊销后重签；
        已登记消费方（HomeBrief）的收窄保存会被接口拒绝。信息源名称可在「接入」页修改，这里按新名称显示。
      </p>`;

    function fillSubjects() {
      const type = root.querySelector("#tk-type").value;
      const names = type === "consumer"
        ? consumers.map((c) => ({ value: c.name, label: c.name }))
        : sources.map((s) => ({ value: s.id, label: s.name }));
      root.querySelector("#tk-subject").innerHTML =
        names.map((n) => `<option value="${esc(n.value)}">${esc(n.label)}</option>`).join("")
        || `<option value="">（无可选）</option>`;
      // 信息源令牌只支持 read（写能力只认消费方主体）；切到信息源时锁定为读
      const scope = root.querySelector("#tk-scope");
      const writeOpt = scope.querySelector('option[value="write"]');
      if (type === "source") {
        scope.value = "read";
        writeOpt.disabled = true;
      } else {
        writeOpt.disabled = false;
      }
    }
    fillSubjects();
    root.querySelector("#tk-type").addEventListener("change", fillSubjects);

    function setMsg(text) {
      const msg = root.querySelector("#tk-msg");
      msg.textContent = text || "";
      msg.hidden = !text;
    }

    root.querySelector("#tk-issue").addEventListener("click", async () => {
      root.querySelector("#tk-plaintext").hidden = true;
      setMsg("");
      try {
        const res = await api("/api/ih/tokens", {
          method: "POST",
          body: JSON.stringify({
            subject_type: root.querySelector("#tk-type").value,
            subject_id: root.querySelector("#tk-subject").value,
            scope: root.querySelector("#tk-scope").value,
            label: root.querySelector("#tk-label").value.trim(),
          }),
        });
        const tok = (res || {}).token || {};
        if (!tok.token) {
          setMsg("签发失败：" + ((res || {}).error || JSON.stringify(res)));
          return;
        }
        root.querySelector("#tk-plaintext-value").textContent = tok.token;
        root.querySelector("#tk-plaintext").hidden = false;
        await rerenderTable();
      } catch (e) {
        setMsg("签发失败：" + (e.message || e));
      }
    });

    async function revoke(id) {
      if (!window.confirm("确认吊销令牌 #" + id + "？消费方立即 401。")) return;
      try {
        await api("/api/ih/tokens/" + encodeURIComponent(id), { method: "DELETE" });
        await rerenderTable();
      } catch (e) {
        window.alert("吊销失败：" + (e.message || e));
      }
    }

    /* 编辑（label/scope）：把该行 <li> 换成内联表单；保存走 PATCH，明文不变。
       信息源令牌只有读权限，不显示权限下拉。 */
    function startEdit(li, t) {
      const isSource = t.subject_type === "source";
      li.innerHTML = `#${t.id} <code>${esc(t.token_prefix)}…</code>
        <input data-edit-label maxlength="100" value="${esc(t.label || "")}"
               placeholder="备注（可清空）" style="width:14em">
        ${isSource ? '<span class="tiny">权限：读</span>' : `
        <select data-edit-scope>
          <option value="read">读（read）</option>
          <option value="write">写（write）</option>
        </select>`}
        <button class="btn btn--sm btn--primary" data-edit-save>保存</button>
        <button class="btn btn--sm" data-edit-cancel>取消</button>`;
      if (!isSource) li.querySelector("[data-edit-scope]").value = t.scope || "read";
      li.querySelector("[data-edit-cancel]").addEventListener("click", () => rerenderTable());
      li.querySelector("[data-edit-save]").addEventListener("click", async () => {
        const label = li.querySelector("[data-edit-label]").value.trim();
        const scope = isSource ? "read" : li.querySelector("[data-edit-scope]").value;
        if (!isSource && scope !== (t.scope || "read")
            && (t.scope || "read") === "read"
            && !window.confirm(`确认把令牌 #${t.id} 从「读」提到「写」？保存即生效。`)) return;
        try {
          const res = await api("/api/ih/tokens/" + encodeURIComponent(t.id), {
            method: "PATCH",
            body: JSON.stringify(isSource ? { label } : { label, scope }),
          });
          const changes = (res || {}).changes || {};
          setMsg(Object.keys(changes).length
            ? `已保存 #${t.id}：` + Object.entries(changes)
                .map(([k, v]) => `${k} ${v.from || "（空）"}→${v.to}`).join("，")
            : "");
          await rerenderTable();
        } catch (e) {
          window.alert("保存失败：" + (e.message || e));
        }
      });
    }

    function sourceTokensHtml(tokens) {
      if (!tokens.length) {
        return `<h3>信息源令牌</h3><p class="tiny">还没有为信息源签发令牌（签发时「主体」选「信息源」）。</p>`;
      }
      const groups = new Map();
      for (const t of tokens) {
        const key = t.subject_id;
        if (!groups.has(key)) {
          groups.set(key, {
            id: key,
            name: t.subject_display || sourceLabel(key),
            tokens: [],
          });
        }
        groups.get(key).tokens.push(t);
      }
      const rows = [...groups.values()].map((g) => {
        const lastUsed = g.tokens.map((t) => t.last_used_at).filter(Boolean).sort().pop();
        const list = g.tokens.map((t) => `<li data-token-li="${t.id}">#${t.id} <code>${esc(t.token_prefix)}…</code>
            ${t.label ? esc(t.label) + " " : ""}${t.revoked_at ? `已吊销（${esc(fmtTime(t.revoked_at))}）` : "有效"}
            ${t.last_used_at ? ` · 最近使用 ${esc(fmtTime(t.last_used_at))}` : ""}
            ${!t.revoked_at ? ` <button class="btn btn--sm" data-edit="${t.id}">编辑</button>
            <button class="btn btn--sm" data-revoke="${t.id}">吊销</button>` : ""}</li>`).join("");
        return `<tr>
          <td><strong>${esc(g.name)}</strong><br><span class="tiny"><code>${esc(g.id)}</code></span></td>
          <td class="tiny"><ul class="tiny">${list}</ul></td>
          <td class="tiny">${lastUsed ? esc(fmtTime(lastUsed)) : "-"}</td>
        </tr>`;
      }).join("");
      return `<h3>信息源令牌</h3>
        <div class="tablewrap"><table class="table table--wide">
          <thead><tr><th scope="col">信息源</th><th scope="col">令牌</th><th scope="col">最近使用</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>`;
    }

    async function rerenderTable() {
      const data = await ihGet("consumers");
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
            <ul class="tiny">${issued.map((t) => `<li data-token-li="${t.id}">#${t.id} <code>${esc(t.token_prefix)}…</code>
              ${t.scope === "write" ? "（写）" : ""}
              ${t.revoked_at ? `已吊销（${esc(fmtTime(t.revoked_at))}）` : "有效"}
              ${t.last_used_at ? ` · 最近使用 ${esc(fmtTime(t.last_used_at))}` : ""}
              ${!t.revoked_at ? ` <button class="btn btn--sm" data-edit="${t.id}">编辑</button>
              <button class="btn btn--sm" data-revoke="${t.id}">吊销</button>` : ""}</li>`).join("")}</ul>
          </details>` : "";
        const writeRoutes = (c.allow_write || []).length
          ? c.allow_write.map(esc).join("、")
          : "—（只读）";
        const visibleKinds = (c.kinds || []).map((k) =>
          `<span title="内部 ID: ${esc(k)}">${esc(kindLabel(k))}</span>`).join("、");
        const visibleSources = (c.sources || []).map((s) =>
          `<span title="内部 ID: ${esc(s)}">${esc(sourceLabel(s))}</span>`).join("、");
        return `<tr>
          <td><strong>${esc(c.name)}</strong>${c.admin ? ' <span class="badge badge--ok"><span class="dot"></span>管理</span>' : ""}</td>
          <td class="tiny">${visibleKinds || "全部类型"}</td>
          <td class="tiny">${visibleSources || "全部来源"}</td>
          <td class="tiny">${writeRoutes}</td>
          <td class="tiny">${tokenSource}${issuedList}</td>
          <td class="tiny">${lastUsed ? esc(fmtTime(lastUsed)) : "-"}</td>
        </tr>`;
      }).join("");
      const tbody = root.querySelector("#tk-rows");
      tbody.innerHTML = rows || `<tr><td colspan="6" class="tiny">（无消费方）</td></tr>`;
      root.querySelector("#tk-source-tokens").innerHTML = sourceTokensHtml(data.source_tokens || []);
      const issuedTokens = {};
      for (const c of (data.consumers || [])) {
        for (const t of (c.issued_tokens || [])) issuedTokens[t.id] = t;
      }
      for (const t of (data.source_tokens || [])) issuedTokens[t.id] = t;
      root.querySelectorAll("[data-edit]").forEach((btn) => {
        const li = btn.closest("[data-token-li]");
        btn.addEventListener("click", () => {
          const t = issuedTokens[btn.dataset.edit];
          if (t) startEdit(li, t);
        });
      });
      root.querySelectorAll("[data-revoke]").forEach((btn) => {
        btn.addEventListener("click", () => revoke(btn.dataset.revoke));
      });
    }
    await rerenderTable();
  },
};
