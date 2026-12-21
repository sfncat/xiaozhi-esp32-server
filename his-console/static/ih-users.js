/* 取用页（R1.4；2026-12-21 令牌管理界面重做）：
   1) 已签发令牌：扁平列表（消费方 + 信息源），筛选、行内展开编辑、吊销；
   2) 生成新令牌：清晰的表单（用途 / 主体 / 权限），明文只显示一次 + 一键复制；
   3) 消费方与权限：卡片总览（可看类型/来源、可写路由、令牌来源、最近使用）。
   信息源显示名称来自接入页可编辑的 display_name，这里一律优先显示名称。 */
"use strict";

window.CPAGES = window.CPAGES || {};
CPAGES.users = {
  async render(root) {
    const { esc, api, ihGet, fmtTime, fmtDay } = window.H;
    root.innerHTML = `<p class="tiny">加载中…</p>`;

    const state = {
      consumers: [],
      sources: [],
      kindNames: {},
      tokens: [],
      filter: "all",
      editingId: null,
    };

    const sourceLabel = (id) => {
      const hit = state.sources.find((s) => s.id === id);
      return hit ? hit.name : id;
    };
    const kindLabel = (id) => state.kindNames[id] || id;
    const fmtStamp = (iso) => {
      if (!iso) return "-";
      return `${fmtDay(iso).slice(5)} ${fmtTime(iso)}`;
    };
    const subjectDisplay = (t) => {
      if (t.subject_display) return t.subject_display;
      return t.subject_type === "source" ? sourceLabel(t.subject_id) : t.subject_id;
    };

    root.innerHTML = `
      <section class="tk-panel">
        <div class="tk-panel__head">
          <div><p class="tk-eyebrow">接入管理</p><h2>已签发令牌</h2></div>
          <span id="tk-count" class="tiny"></span>
        </div>
        <p class="tk-note">每枚令牌绑定一个主体（消费方或信息源）和读写权限。吊销立即生效；改备注或权限不会换明文。信息源名称在「接入」页修改，这里按新名称显示。</p>
        <div class="tk-toolbar" id="tk-filter"></div>
        <p id="tk-list-msg" class="tk-msg" role="status" hidden></p>
        <div id="tk-list" class="tk-list"></div>
      </section>

      <section class="tk-panel">
        <div class="tk-panel__head">
          <div><p class="tk-eyebrow">接入管理</p><h2>生成新令牌</h2></div>
        </div>
        <p class="tk-note">给消费方或信息源发一个最小权限令牌。明文只显示这一次，丢了就吊销重新生成。</p>
        <form id="tk-issue-form" class="tk-form" novalidate>
          <label class="tk-field">
            <span>用途 / 备注</span>
            <input id="tk-label" maxlength="100" placeholder="例如：hb 待办写回、飞书展览送数据">
          </label>
          <fieldset class="tk-fieldset">
            <legend>令牌给谁</legend>
            <div class="tk-choice-grid tk-choice-grid--two">
              <label class="tk-choice is-selected" data-choice="type">
                <input type="radio" name="tk-type" value="consumer" checked>
                <span><strong>消费方</strong><small>读信息中心数据；有可写路由时可调写接口</small></span>
              </label>
              <label class="tk-choice" data-choice="type">
                <input type="radio" name="tk-type" value="source">
                <span><strong>信息源</strong><small>给信息源送数据用，只读</small></span>
              </label>
            </div>
          </fieldset>
          <div class="tk-form-row">
            <label class="tk-field">
              <span>主体</span>
              <select id="tk-subject"></select>
            </label>
            <fieldset class="tk-fieldset">
              <legend>权限</legend>
              <div class="tk-choice-grid tk-choice-grid--two">
                <label class="tk-choice is-selected" data-choice="scope">
                  <input type="radio" name="tk-scope" value="read" checked>
                  <span><strong>只读</strong><small>只能查询 / 订阅</small></span>
                </label>
                <label class="tk-choice" data-choice="scope" id="tk-write-choice">
                  <input type="radio" name="tk-scope" value="write">
                  <span><strong>可写</strong><small>还能调该消费方的可写路由</small></span>
                </label>
              </div>
            </fieldset>
          </div>
          <div class="tk-actions">
            <button class="btn btn--primary" type="submit" id="tk-issue">生成令牌</button>
            <span id="tk-issue-msg" class="tk-msg" role="status"></span>
          </div>
        </form>
        <div id="tk-result" class="tk-result" hidden>
          <h3>令牌已生成</h3>
          <p class="tiny">明文只显示这一次，请立即保存；关闭本页后无法找回。</p>
          <div class="tk-result__row">
            <code id="tk-result-value"></code>
            <button class="btn btn--sm" type="button" id="tk-copy">复制</button>
          </div>
          <p class="tiny" id="tk-result-meta"></p>
        </div>
      </section>

      <section class="tk-panel">
        <div class="tk-panel__head">
          <div><p class="tk-eyebrow">权限总览</p><h2>消费方与权限</h2></div>
        </div>
        <p class="tk-note">消费方配置里允许看的类型 / 来源、可写路由与环境变量令牌；已登记消费方（HomeBrief）的收窄保存会被接口拒绝。</p>
        <div id="tk-consumers" class="tk-consumer-grid"></div>
      </section>`;

    /* ------------------------------------------------------------ 数据加载 */

    async function loadData() {
      const [cons, cfgResp] = await Promise.all([ihGet("consumers"), ihGet("config")]);
      const cfg = (cfgResp && cfgResp.config) || {};
      state.sources = Object.entries(cfg.sources || {}).map(([id, s]) => ({
        id, name: (s && s.display_name) || id,
      }));
      state.kindNames = Object.fromEntries(Object.entries(cfg.kinds || {}).map(([id, k]) => [
        id, (k && k.display_name) || id,
      ]));
      state.consumers = cons.consumers || [];
      const tokens = [];
      for (const c of state.consumers) {
        for (const t of (c.issued_tokens || [])) {
          tokens.push({
            ...t,
            subject_type: t.subject_type || "consumer",
            subject_id: t.subject_id || c.name,
            subject_display: t.subject_display || c.name,
          });
        }
      }
      for (const t of (cons.source_tokens || [])) {
        tokens.push({
          ...t,
          subject_type: "source",
          subject_display: t.subject_display || sourceLabel(t.subject_id),
        });
      }
      tokens.sort((a, b) => {
        const ra = a.revoked_at ? 1 : 0;
        const rb = b.revoked_at ? 1 : 0;
        if (ra !== rb) return ra - rb;
        return (b.id || 0) - (a.id || 0);
      });
      state.tokens = tokens;
    }

    /* ------------------------------------------------------------ 小工具 */

    function setIssueMsg(text, ok) {
      const el = root.querySelector("#tk-issue-msg");
      el.textContent = text || "";
      el.className = "tk-msg" + (text ? (ok ? " is-ok" : " is-error") : "");
    }

    function showListMsg(text, ok = true) {
      const el = root.querySelector("#tk-list-msg");
      el.textContent = text || "";
      el.hidden = !text;
      el.className = "tk-msg" + (text ? (ok ? " is-ok" : " is-error") : "");
    }

    function selectedRadio(name) {
      return root.querySelector(`input[name="${name}"]:checked`);
    }

    function syncChoiceGroup(group) {
      root.querySelectorAll(`[data-choice="${group}"]`).forEach((label) => {
        const input = label.querySelector("input");
        label.classList.toggle("is-selected", !!(input && input.checked));
      });
    }

    function fillSubjects(preserve) {
      const type = (selectedRadio("tk-type") || {}).value || "consumer";
      const select = root.querySelector("#tk-subject");
      const prev = preserve ? select.value : "";
      const options = type === "consumer"
        ? state.consumers.map((c) => ({ value: c.name, label: c.name }))
        : state.sources.map((s) => ({ value: s.id, label: s.name }));
      select.innerHTML = options.map((o) =>
        `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join("")
        || `<option value="">（无可选）</option>`;
      if (prev && options.some((o) => o.value === prev)) select.value = prev;
      const writeInput = root.querySelector('input[name="tk-scope"][value="write"]');
      const writeLabel = root.querySelector("#tk-write-choice");
      if (type === "source") {
        const readInput = root.querySelector('input[name="tk-scope"][value="read"]');
        if (readInput) readInput.checked = true;
        if (writeInput) writeInput.disabled = true;
        if (writeLabel) writeLabel.classList.add("is-disabled");
      } else {
        if (writeInput) writeInput.disabled = false;
        if (writeLabel) writeLabel.classList.remove("is-disabled");
      }
      syncChoiceGroup("type");
      syncChoiceGroup("scope");
    }

    /* ------------------------------------------------------------ 令牌列表 */

    function editorHtml(t) {
      const isSource = t.subject_type === "source";
      const scope = t.scope || "read";
      const scopeChoices = isSource
        ? `<p class="tiny" style="margin:0">信息源令牌只支持只读（送数据用）。</p>`
        : `<div class="tk-choice-grid tk-choice-grid--two">
            <label class="tk-choice${scope === "read" ? " is-selected" : ""}" data-choice="edit-scope">
              <input type="radio" name="edit-scope-${t.id}" value="read"${scope === "read" ? " checked" : ""}>
              <span><strong>只读</strong><small>只能查询 / 订阅</small></span>
            </label>
            <label class="tk-choice${scope === "write" ? " is-selected" : ""}" data-choice="edit-scope">
              <input type="radio" name="edit-scope-${t.id}" value="write"${scope === "write" ? " checked" : ""}>
              <span><strong>可写</strong><small>还能调该消费方的可写路由</small></span>
            </label>
          </div>`;
      return `<div class="tk-item__editor" data-editor="${t.id}">
          <div class="tk-editor-grid">
            <label class="tk-field">
              <span>用途 / 备注</span>
              <input data-edit-label maxlength="100" value="${esc(t.label || "")}" placeholder="用途（可清空）">
            </label>
            <fieldset class="tk-fieldset"><legend>权限</legend>${scopeChoices}</fieldset>
          </div>
          <div class="tk-actions">
            <button type="button" class="btn btn--primary btn--sm" data-save-token="${t.id}">保存修改</button>
            <button type="button" class="btn btn--sm" data-cancel-edit="${t.id}">取消</button>
            <span class="tiny">保存后立即生效；明文不变、不会回显。</span>
          </div>
        </div>`;
    }

    function renderFilter() {
      const active = state.tokens.filter((t) => !t.revoked_at).length;
      const revoked = state.tokens.length - active;
      const defs = [
        ["all", `全部 ${state.tokens.length}`],
        ["active", `有效 ${active}`],
        ["revoked", `已吊销 ${revoked}`],
      ];
      root.querySelector("#tk-filter").innerHTML = defs.map(([k, label]) =>
        `<button type="button" class="subtab${state.filter === k ? " is-active" : ""}" data-filter="${k}">${esc(label)}</button>`).join("");
      root.querySelector("#tk-count").textContent = state.tokens.length
        ? `共 ${state.tokens.length} 枚 · 有效 ${active} 枚` : "";
    }

    function renderTokenList() {
      const listEl = root.querySelector("#tk-list");
      const rows = state.tokens.filter((t) => {
        if (state.filter === "active") return !t.revoked_at;
        if (state.filter === "revoked") return !!t.revoked_at;
        return true;
      });
      if (!rows.length) {
        listEl.innerHTML = `<div class="tk-empty">${state.tokens.length
          ? "这个筛选下没有令牌。"
          : "还没有签发任何令牌。用下面的表单生成第一枚。"}</div>`;
        return;
      }
      listEl.innerHTML = rows.map((t) => {
        const typeBadge = t.subject_type === "source" ? "信息源" : "消费方";
        const scopeBadge = t.scope === "write"
          ? '<span class="badge badge--info"><span class="dot"></span>可写</span>'
          : '<span class="badge badge--muted"><span class="dot"></span>只读</span>';
        const statusBadge = t.revoked_at
          ? '<span class="badge badge--muted"><span class="dot"></span>已吊销</span>'
          : '<span class="badge badge--ok"><span class="dot"></span>有效</span>';
        return `<article class="tk-item${t.revoked_at ? " is-revoked" : ""}" data-token="${t.id}">
            <div class="tk-item__head">
              <div class="tk-item__main">
                <div class="tk-item__title">
                  <strong>${esc(subjectDisplay(t))}</strong>
                  <span class="badge badge--muted">${typeBadge}</span>
                  ${scopeBadge}${statusBadge}
                </div>
                <div class="tk-item__meta">
                  <span>#${t.id}</span>
                  <span><code>${esc(t.token_prefix || "")}…</code></span>
                  <span>用途：${t.label ? esc(t.label) : "（未填）"}</span>
                  <span>签发：${esc(fmtStamp(t.created_at))}</span>
                  <span>最近使用：${t.last_used_at ? esc(fmtStamp(t.last_used_at)) : "从未"}</span>
                  ${t.revoked_at ? `<span>吊销：${esc(fmtStamp(t.revoked_at))}</span>` : ""}
                </div>
              </div>
              <div class="tk-item__actions">
                ${!t.revoked_at ? `<button type="button" class="btn btn--sm" data-edit-token="${t.id}">编辑</button>
                <button type="button" class="btn btn--sm" data-revoke-token="${t.id}">吊销</button>` : ""}
              </div>
            </div>
            ${state.editingId === t.id ? editorHtml(t) : ""}
          </article>`;
      }).join("");
    }

    /* ------------------------------------------------------------ 消费方卡片 */

    function renderConsumers() {
      const grid = root.querySelector("#tk-consumers");
      if (!state.consumers.length) {
        grid.innerHTML = `<div class="tk-empty">（无消费方）</div>`;
        return;
      }
      const chipList = (arr, labelFn) => arr.map((x) =>
        `<span class="tk-chip" title="内部 ID: ${esc(x)}">${esc(labelFn(x))}</span>`).join("");
      grid.innerHTML = state.consumers.map((c) => {
        const issued = c.issued_tokens || [];
        const active = issued.filter((t) => !t.revoked_at);
        const lastUsed = issued.map((t) => t.last_used_at).filter(Boolean).sort().pop();
        const envName = c.token_env ? `<code>${esc(c.token_env)}</code>` : "";
        let tokenSource;
        if (c.token_source === "env") tokenSource = `环境变量 ${envName}`;
        else if (c.token_source === "issued") tokenSource = `页面签发 ${active.length} 枚有效`;
        else if (c.token_source === "both") tokenSource = `环境变量 ${envName} + 页面签发 ${active.length} 枚有效`;
        else tokenSource = "（未配置令牌）";
        const kinds = chipList(c.kinds || [], kindLabel) || '<span class="tiny">全部类型</span>';
        const srcs = chipList(c.sources || [], sourceLabel) || '<span class="tiny">全部来源</span>';
        const writes = chipList(c.allow_write || [], (x) => x) || '<span class="tiny">—（只读）</span>';
        return `<article class="tk-consumer">
            <div class="tk-consumer__head">
              <strong>${esc(c.name)}</strong>
              ${c.admin ? '<span class="badge badge--ok"><span class="dot"></span>管理</span>' : ""}
            </div>
            <dl class="tk-consumer__rows">
              <div class="tk-consumer__row"><dt>可看类型</dt><dd>${kinds}</dd></div>
              <div class="tk-consumer__row"><dt>可看来源</dt><dd>${srcs}</dd></div>
              <div class="tk-consumer__row"><dt>可写路由</dt><dd>${writes}</dd></div>
              <div class="tk-consumer__row"><dt>令牌来源</dt><dd>${tokenSource}</dd></div>
              <div class="tk-consumer__row"><dt>最近使用</dt><dd>${lastUsed ? esc(fmtStamp(lastUsed)) : "-"}</dd></div>
            </dl>
          </article>`;
      }).join("");
    }

    function renderAll() {
      renderFilter();
      renderTokenList();
      renderConsumers();
    }

    async function refresh() {
      await loadData();
      renderAll();
    }

    /* ------------------------------------------------------------ 事件绑定 */

    root.querySelector("#tk-filter").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-filter]");
      if (!btn) return;
      state.filter = btn.dataset.filter;
      renderFilter();
      renderTokenList();
    });

    root.querySelector("#tk-list").addEventListener("click", async (ev) => {
      const editBtn = ev.target.closest("[data-edit-token]");
      if (editBtn) {
        state.editingId = Number(editBtn.dataset.editToken);
        renderTokenList();
        const input = root.querySelector(`[data-editor="${state.editingId}"] [data-edit-label]`);
        if (input) { input.focus(); input.select(); }
        return;
      }
      const cancelBtn = ev.target.closest("[data-cancel-edit]");
      if (cancelBtn) {
        state.editingId = null;
        renderTokenList();
        return;
      }
      const revokeBtn = ev.target.closest("[data-revoke-token]");
      if (revokeBtn) {
        const id = Number(revokeBtn.dataset.revokeToken);
        const token = state.tokens.find((t) => t.id === id);
        const name = token ? subjectDisplay(token) : `#${id}`;
        if (!window.confirm(`确认吊销令牌 #${id}（${name}）？吊销后立即失效、无法恢复。`)) return;
        try {
          await api("/api/ih/tokens/" + encodeURIComponent(id), { method: "DELETE" });
          if (state.editingId === id) state.editingId = null;
          showListMsg(`已吊销令牌 #${id}（${name}）`);
          await refresh();
        } catch (e) {
          window.alert("吊销失败：" + (e.message || e));
        }
        return;
      }
      const saveBtn = ev.target.closest("[data-save-token]");
      if (saveBtn) {
        const id = Number(saveBtn.dataset.saveToken);
        const token = state.tokens.find((t) => t.id === id);
        const editor = saveBtn.closest("[data-editor]");
        if (!token || !editor) return;
        const label = editor.querySelector("[data-edit-label]").value.trim();
        const isSource = token.subject_type === "source";
        const checked = editor.querySelector('input[type="radio"]:checked');
        const scope = isSource ? "read" : ((checked && checked.value) || "read");
        if (!isSource && scope !== (token.scope || "read")
            && (token.scope || "read") === "read"
            && !window.confirm(`确认把令牌 #${id} 从「只读」提到「可写」？保存即生效。`)) return;
        try {
          const res = await api("/api/ih/tokens/" + encodeURIComponent(id), {
            method: "PATCH",
            body: JSON.stringify(isSource ? { label } : { label, scope }),
          });
          const changes = (res || {}).changes || {};
          state.editingId = null;
          showListMsg(Object.keys(changes).length
            ? `已保存令牌 #${id}：` + Object.entries(changes)
                .map(([k, v]) => `${k === "label" ? "用途" : "权限"} ${v.from || "（空）"} → ${v.to}`).join("，")
            : `令牌 #${id} 无变化`);
          await refresh();
        } catch (e) {
          window.alert("保存失败：" + (e.message || e));
        }
      }
    });

    root.querySelector("#tk-list").addEventListener("change", (ev) => {
      const input = ev.target;
      if (!input || !input.name || !input.name.startsWith("edit-scope-")) return;
      const editor = input.closest("[data-editor]");
      if (!editor) return;
      editor.querySelectorAll('[data-choice="edit-scope"]').forEach((label) => {
        const radio = label.querySelector("input");
        label.classList.toggle("is-selected", !!(radio && radio.checked));
      });
    });

    root.querySelector("#tk-issue-form").addEventListener("change", (ev) => {
      const target = ev.target;
      if (!target || !target.name) return;
      if (target.name === "tk-type") {
        fillSubjects(false);
      } else if (target.name === "tk-scope") {
        syncChoiceGroup("scope");
      }
    });

    root.querySelector("#tk-issue-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      setIssueMsg("");
      const type = (selectedRadio("tk-type") || {}).value || "consumer";
      const subjectId = root.querySelector("#tk-subject").value;
      const scope = (selectedRadio("tk-scope") || {}).value || "read";
      const label = root.querySelector("#tk-label").value.trim();
      if (!subjectId) {
        setIssueMsg("请选择一个主体", false);
        return;
      }
      const btn = root.querySelector("#tk-issue");
      btn.disabled = true;
      setIssueMsg("提交中…", true);
      try {
        const res = await api("/api/ih/tokens", {
          method: "POST",
          body: JSON.stringify({
            subject_type: type, subject_id: subjectId, scope, label,
          }),
        });
        const tok = (res || {}).token || {};
        if (!tok.token) {
          setIssueMsg("签发失败：" + ((res || {}).error || JSON.stringify(res)), false);
          return;
        }
        const subjectName = tok.subject_type === "source" ? sourceLabel(tok.subject_id) : tok.subject_id;
        root.querySelector("#tk-result-value").textContent = tok.token;
        root.querySelector("#tk-result-meta").textContent =
          `主体：${subjectName}（${tok.subject_type === "source" ? "信息源" : "消费方"}）`
          + ` · 权限：${tok.scope === "write" ? "可写" : "只读"} · 编号 #${tok.id}`;
        root.querySelector("#tk-result").hidden = false;
        root.querySelector("#tk-label").value = "";
        setIssueMsg("已生成", true);
        showListMsg(`已生成令牌 #${tok.id}（${subjectName}）`);
        await refresh();
      } catch (e) {
        setIssueMsg("签发失败：" + (e.message || e), false);
      } finally {
        btn.disabled = false;
      }
    });

    root.querySelector("#tk-copy").addEventListener("click", async () => {
      const value = root.querySelector("#tk-result-value").textContent || "";
      if (!value) return;
      const btn = root.querySelector("#tk-copy");
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(value);
        } else {
          const ta = document.createElement("textarea");
          ta.value = value;
          ta.style.position = "fixed";
          ta.style.opacity = "0";
          document.body.appendChild(ta);
          ta.select();
          document.execCommand("copy");
          document.body.removeChild(ta);
        }
        btn.textContent = "已复制";
        setTimeout(() => { btn.textContent = "复制"; }, 1500);
      } catch (e) {
        window.alert("复制失败，请手动选中复制");
      }
    });

    /* ------------------------------------------------------------ 首次渲染 */

    try {
      await loadData();
    } catch (e) {
      root.querySelector("#tk-list").innerHTML =
        `<div class="tk-empty">加载失败：${esc(e.message || e)}</div>`;
      return;
    }
    fillSubjects(false);
    renderAll();
  },
};
