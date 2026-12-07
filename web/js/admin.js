import { apiFetch } from "./api.js?v=0.4.3";
import { esc, showConfirmModal, showFormModal } from "./shell.js?v=0.4.3";

export function initAdminModule() {
  const feedbackEl = document.getElementById("admin-feedback");
  const contentEl = document.getElementById("admin-content");
  const subBtns = document.querySelectorAll("[data-admin-subtab]");
  const validSubtabs = new Set(["users", "invites", "cleanup", "models", "mcp", "audit"]);
  let activeSubtab = "users";

  function syncSubtabFromUrl() {
    const parts = window.location.pathname.split("/").filter(Boolean);
    const candidate = parts[0] === "admin" && parts[1] && validSubtabs.has(parts[1]) ? parts[1] : "users";
    activeSubtab = candidate;
    subBtns.forEach((x) => x.classList.toggle("active", x.dataset.adminSubtab === activeSubtab));
  }

  function notify(msg, type = "info") {
    if (!msg) {
      feedbackEl.classList.add("hidden");
      return;
    }
    feedbackEl.className = `alert alert-${type}`;
    feedbackEl.textContent = msg;
    feedbackEl.classList.remove("hidden");
  }

  subBtns.forEach((b) => {
    b.addEventListener("click", () => {
      activeSubtab = b.dataset.adminSubtab;
      const targetUrl = activeSubtab === "users" ? "/admin" : `/admin/${encodeURIComponent(activeSubtab)}`;
      if (window.location.pathname !== targetUrl) {
        window.history.pushState({}, "", targetUrl);
      }
      subBtns.forEach((x) => x.classList.toggle("active", x.dataset.adminSubtab === activeSubtab));
      notify("");
      renderCurrent();
    });
  });

  window.addEventListener("popstate", () => {
    syncSubtabFromUrl();
    notify("");
    renderCurrent();
  });

  syncSubtabFromUrl();

  async function renderCurrent() {
    try {
      if (activeSubtab === "users") await renderUsers();
      else if (activeSubtab === "invites") await renderInvites();
      else if (activeSubtab === "cleanup") await renderCleanup();
      else if (activeSubtab === "models") await renderModelsPing();
      else if (activeSubtab === "mcp") await renderMcpSettings();
      else if (activeSubtab === "audit") await renderAuditLogs();
    } catch (err) {
      notify(err.message, "error");
    }
  }

  async function renderUsers() {
    const users = await apiFetch("/api/admin/users");
    const org = await apiFetch("/api/admin/org-settings");
    const labels = org.role_labels || { "1": "Admin", "2": "Teacher", "3": "Student" };

    contentEl.innerHTML = `
      <div class="admin-section">
        <h3>Create User</h3>
        <form id="admin-create-user-form" class="inline-form">
          <label>Email <input type="email" id="acu-email" required /></label>
          <label>Name <input type="text" id="acu-name" required /></label>
          <label>Password <input type="password" id="acu-pw" required minlength="6" /></label>
          <label>Role
            <select id="acu-level">
              <option value="2">Level 2 (${esc(labels["2"])})</option>
              <option value="3" selected>Level 3 (${esc(labels["3"])})</option>
            </select>
          </label>
          <button type="submit" class="btn btn-primary btn-sm">Create</button>
        </form>
      </div>

      <div class="admin-section">
        <h3>All Users (Level 1–3)</h3>
        <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr><th>Email</th><th>Name</th><th>Role</th><th>Status</th><th>Data Purged</th><th>Actions</th></tr>
          </thead>
          <tbody>
            ${users.map((u) => {
              const isSelfOrAdmin = Number(u.access_level) <= 1;
              const isDeleted = u.status === "deleted";
              return `
                <tr>
                  <td>${esc(u.email)}</td>
                  <td>${u.status === "pending" ? `<span class="name-with-status"><span class="status-dot status-dot-pending" title="Account pending administrator approval"></span><span>${esc(u.display_name)}</span></span>` : esc(u.display_name)}</td>
                  <td>
                    ${isSelfOrAdmin || isDeleted
                      ? `${esc(u.role_label)} (L${u.access_level})`
                      : `<select data-role-user="${esc(u.id)}">
                           <option value="2" ${u.access_level === 2 ? "selected" : ""}>L2: ${esc(labels["2"])}</option>
                           <option value="3" ${u.access_level === 3 ? "selected" : ""}>L3: ${esc(labels["3"])}</option>
                         </select>`}
                  </td>
                  <td><span class="pill ${u.status === "active" ? "pill-ok" : u.status === "pending" ? "pill-warn" : u.status === "suspended" ? "pill-err" : ""}">${esc(u.status)}</span>${u.suspended_reason ? `<div class="small muted">${esc(u.suspended_reason)}</div>` : ""}</td>
                  <td>${u.data_purged ? "Yes" : "No"}</td>
                  <td>
                    ${isSelfOrAdmin || isDeleted ? `<span class="muted small">—</span>` : `
                      <div class="row-actions">
                        ${u.status === "active"
                          ? `<button type="button" class="btn btn-secondary btn-sm" data-suspend="${esc(u.id)}" data-susp-email="${esc(u.email)}">Suspend</button>`
                          : `<button type="button" class="btn btn-primary btn-sm" data-unsuspend="${esc(u.id)}">${u.status === "pending" ? "Approve" : "Unsuspend"}</button>`}
                        <label class="small" style="display:flex;align-items:center;gap:4px;">
                          <input type="checkbox" data-purge-chk="${esc(u.id)}" /> purge data
                        </label>
                        <button type="button" class="btn btn-danger btn-sm" data-del-user="${esc(u.id)}" data-del-email="${esc(u.email)}">Delete</button>
                      </div>
                    `}
                  </td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
        </div>
      </div>
    `;

    document.getElementById("admin-create-user-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      await apiFetch("/api/admin/users", {
        method: "POST",
        body: JSON.stringify({
          email: document.getElementById("acu-email").value.trim(),
          display_name: document.getElementById("acu-name").value.trim(),
          password: document.getElementById("acu-pw").value,
          access_level: Number(document.getElementById("acu-level").value),
        }),
      });
      notify("User created.", "success");
      await renderUsers();
    });

    contentEl.querySelectorAll("[data-role-user]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        await apiFetch(`/api/admin/users/${encodeURIComponent(sel.dataset.roleUser)}`, {
          method: "PATCH",
          body: JSON.stringify({ access_level: Number(sel.value) }),
        });
        notify("Role updated.", "success");
        await renderUsers();
      });
    });

    contentEl.querySelectorAll("[data-suspend]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await showFormModal({
          title: `Suspend ${btn.dataset.suspEmail}`,
          submitLabel: "Suspend Account",
          fields: [
            { name: "reason", label: "Suspension Reason", value: "Policy violation / temporary hold", required: true },
          ],
        });
        if (!res) return;
        await apiFetch(`/api/admin/users/${encodeURIComponent(btn.dataset.suspend)}/suspend`, {
          method: "POST",
          body: JSON.stringify({ reason: res.reason }),
        });
        notify("User suspended and notification recorded.", "success");
        await renderUsers();
      });
    });

    contentEl.querySelectorAll("[data-unsuspend]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await apiFetch(`/api/admin/users/${encodeURIComponent(btn.dataset.unsuspend)}/unsuspend`, {
          method: "POST",
        });
        notify("User reactivated.", "success");
        await renderUsers();
      });
    });

    contentEl.querySelectorAll("[data-del-user]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const uid = btn.dataset.delUser;
        const chk = contentEl.querySelector(`[data-purge-chk="${uid}"]`);
        const purge = Boolean(chk && chk.checked);
        const ok = await showConfirmModal({
          title: "Delete User",
          message: purge
            ? `Delete ${btn.dataset.delEmail} AND permanently erase all their chats, repositories, and workspaces?`
            : `Delete ${btn.dataset.delEmail}? (Their stored data will be preserved on the server.)`,
          confirmLabel: "Delete User",
          danger: true,
        });
        if (!ok) return;
        await apiFetch(`/api/admin/users/${encodeURIComponent(uid)}?purge_data=${purge ? "true" : "false"}`, {
          method: "DELETE",
        });
        notify(purge ? "User deleted and data purged." : "User deleted (data preserved).", "success");
        await renderUsers();
      });
    });
  }

  async function renderInvites() {
    const [invites, org] = await Promise.all([
      apiFetch("/api/admin/invites"),
      apiFetch("/api/admin/org-settings"),
    ]);
    const labels = org.role_labels || { "2": "Teacher", "3": "Student" };

    contentEl.innerHTML = `
      <div class="admin-section">
        <h3>Send Direct Account Invite</h3>
        <form id="admin-invite-form" class="inline-form">
          <label>Recipient Email <input type="email" id="inv-email" required placeholder="teacher@school.edu" /></label>
          <label>Target Role
            <select id="inv-level">
              <option value="2" selected>Level 2 (${esc(labels["2"])})</option>
              <option value="3">Level 3 (${esc(labels["3"])})</option>
            </select>
          </label>
          <button type="submit" class="btn btn-primary btn-sm">Generate Invite</button>
        </form>
        <div id="latest-invite-box" class="alert alert-info hidden"></div>
      </div>

      <div class="admin-section">
        <h3>Invite History</h3>
        <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>Email</th><th>Level</th><th>Status</th><th>Expires</th><th>Token</th><th>Action</th></tr></thead>
          <tbody>
            ${invites.map((i) => `
              <tr>
                <td>${esc(i.email)}</td>
                <td>L${i.target_access_level}</td>
                <td><span class="pill">${esc(i.status)}</span></td>
                <td class="small">${esc((i.expires_at || "").slice(0, 19))}</td>
                <td class="small"><code>${esc(i.token)}</code></td>
                <td>
                  ${i.status === "pending"
                    ? `<button type="button" class="btn btn-danger btn-sm" data-revoke-inv="${esc(i.id)}">Revoke</button>`
                    : "—"}
                </td>
              </tr>
            `).join("")}
          </tbody>
        </table>
        </div>
      </div>
    `;

    document.getElementById("admin-invite-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const res = await apiFetch("/api/admin/invites", {
        method: "POST",
        body: JSON.stringify({
          email: document.getElementById("inv-email").value.trim(),
          target_access_level: Number(document.getElementById("inv-level").value),
        }),
      });
      await renderInvites();
      const box = document.getElementById("latest-invite-box");
      if (box) {
        const token = res.invite_token || res.invite?.token || "";
        const url = res.invite_url || "";
        box.innerHTML = `
          <div>Invite created for <strong>${esc(res.invite.email)}</strong>.</div>
          <div class="small" style="margin-top:8px;">
            <div><strong>Invite URL:</strong> <code>${esc(url)}</code> <button type="button" class="btn btn-secondary btn-sm" id="copy-inv-url-btn">Copy URL</button></div>
            <div style="margin-top:6px;"><strong>Invite Token:</strong> <code>${esc(token)}</code> <button type="button" class="btn btn-secondary btn-sm" id="copy-inv-tok-btn">Copy Token</button></div>
          </div>
        `;
        box.classList.remove("hidden");
        document.getElementById("copy-inv-url-btn")?.addEventListener("click", () => {
          navigator.clipboard?.writeText(url).catch(() => {});
        });
        document.getElementById("copy-inv-tok-btn")?.addEventListener("click", () => {
          navigator.clipboard?.writeText(token).catch(() => {});
        });
      }
    });

    contentEl.querySelectorAll("[data-revoke-inv]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await apiFetch(`/api/admin/invites/${encodeURIComponent(btn.dataset.revokeInv)}`, { method: "DELETE" });
        notify("Invite revoked.", "success");
        await renderInvites();
      });
    });
  }

  async function renderCleanup() {
    const rows = await apiFetch("/api/admin/cleanup/deleted-users");
    contentEl.innerHTML = `
      <div class="admin-section">
        <h3>Deleted Users With Retained Data</h3>
        <p class="muted small">Deleting a user preserves their server data by default. Select accounts below to permanently purge their chats, personal repositories, workspaces, and RAG files.</p>
        ${rows.length === 0 ? `<p class="muted">No deleted users with retained data.</p>` : `
          <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Select</th><th>Email</th><th>Deleted At</th><th>Chats</th><th>Messages</th><th>Workspaces</th></tr></thead>
            <tbody>
              ${rows.map((r) => `
                <tr>
                  <td><input type="checkbox" class="cleanup-chk" value="${esc(r.id)}" /></td>
                  <td>${esc(r.email)}</td>
                  <td class="small">${esc((r.deleted_at || "").slice(0, 19))}</td>
                  <td>${r.chat_count || 0}</td>
                  <td>${r.message_count || 0}</td>
                  <td>${r.workspace_count || 0}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
          </div>
          <div style="margin-top:12px;">
            <button type="button" id="purge-selected-btn" class="btn btn-danger btn-sm">Purge Selected Data</button>
          </div>
        `}
      </div>
    `;

    const purgeBtn = document.getElementById("purge-selected-btn");
    if (purgeBtn) {
      purgeBtn.addEventListener("click", async () => {
        const ids = Array.from(contentEl.querySelectorAll(".cleanup-chk:checked")).map((c) => c.value);
        if (!ids.length) return;
        const ok = await showConfirmModal({
          title: "Purge Deleted User Data",
          message: `Permanently purge stored data for ${ids.length} deleted user(s)?`,
          confirmLabel: "Purge Data",
          danger: true,
        });
        if (!ok) return;
        await apiFetch("/api/admin/cleanup/purge", {
          method: "POST",
          body: JSON.stringify({ user_ids: ids }),
        });
        notify("Selected user data purged.", "success");
        await renderCleanup();
      });
    }
  }

  async function renderModelsPing() {
    const providers = await apiFetch("/api/providers");
    contentEl.innerHTML = `
      <div class="admin-section">
        <h3>Server-Side LLM Providers</h3>
        <p class="muted small">All LLM connections run strictly server-side. Local providers (Ollama, Custom) are optional and disabled until configured with a server-reachable URL.</p>
        <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>Provider</th><th>Type</th><th>Status</th><th>Default</th><th>Models</th><th>Actions</th></tr></thead>
          <tbody>
            ${providers.map((p) => {
              const statusPill = p.connected
                ? `<span class="pill pill-ok">Connected</span>`
                : (p.configured
                  ? `<span class="pill pill-err">Offline</span>`
                  : `<span class="pill pill-warn">Not Configured</span>`);
              const defaultCell = p.is_default
                ? `<span class="pill pill-ok">Default</span>`
                : `<span class="muted small">—</span>`;
              return `
                <tr>
                  <td><strong>${esc(p.provider_id)}</strong><div class="small muted">${esc(p.name)}</div></td>
                  <td class="small">${p.is_local ? "Local (Server)" : "Cloud API"}</td>
                  <td>${statusPill}<div class="small muted">${esc(p.status_message || "")}</div></td>
                  <td>${defaultCell}</td>
                  <td>${p.models_count ?? 0}</td>
                  <td>
                    <div class="row-actions">
                      ${p.configured && !p.is_default ? `<button type="button" class="btn btn-secondary btn-sm" data-default-prov="${esc(p.provider_id)}">Set Default</button>` : ""}
                      ${p.configured ? `<button type="button" class="btn btn-danger btn-sm" data-disable-prov="${esc(p.provider_id)}">Disable</button>` : ""}
                    </div>
                  </td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
        </div>
      </div>

      <div class="admin-section">
        <h3>Ping Provider / Model Availability</h3>
        <form id="ping-form" class="inline-form">
          <label>Provider
            <select id="ping-provider">
              ${providers.map((p) => `<option value="${esc(p.provider_id)}">${esc(p.provider_id)} (${p.connected ? "connected" : (p.configured ? "offline" : "not configured")})</option>`).join("")}
            </select>
          </label>
          <label>Model ID (optional, tests warmup)
            <input type="text" id="ping-model-id" placeholder="e.g. llama3.2:latest or gpt-4o-mini" />
          </label>
          <button type="submit" class="btn btn-primary btn-sm">Ping</button>
        </form>
        <div id="ping-result" class="alert hidden"></div>
      </div>

      <div class="admin-section">
        <h3>Configure Provider API Key or Endpoint</h3>
        <form id="key-form" class="inline-form">
          <label>Provider
            <select id="key-provider">
              ${providers.map((p) => `<option value="${esc(p.provider_id)}">${esc(p.provider_id)}</option>`).join("")}
            </select>
          </label>
          <label>API Key or Base URL
            <input type="text" id="key-val" required placeholder="sk-... or http://localhost:11434" style="min-width:280px;" />
          </label>
          <button type="submit" class="btn btn-secondary btn-sm">Save to .env</button>
        </form>
      </div>
    `;

    contentEl.querySelectorAll("[data-default-prov]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.defaultProv;
        const res = await apiFetch("/api/admin/config/default-provider", {
          method: "POST",
          body: JSON.stringify({ provider_id: pid }),
        });
        notify(res.message, "success");
        await renderModelsPing();
      });
    });

    contentEl.querySelectorAll("[data-disable-prov]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.disableProv;
        const ok = await showConfirmModal({
          title: "Disable Provider",
          message: `Remove stored URL / API key for '${pid}' from the server configuration?`,
          confirmLabel: "Disable",
          danger: true,
        });
        if (!ok) return;
        const res = await apiFetch(`/api/admin/config/api-key/${encodeURIComponent(pid)}`, {
          method: "DELETE",
        });
        notify(res.message, res.success ? "success" : "error");
        await renderModelsPing();
      });
    });

    document.getElementById("ping-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const box = document.getElementById("ping-result");
      box.className = "alert alert-info";
      box.textContent = "Pinging...";
      box.classList.remove("hidden");
      const res = await apiFetch("/api/admin/ping-model", {
        method: "POST",
        body: JSON.stringify({
          provider_id: document.getElementById("ping-provider").value,
          model_id: document.getElementById("ping-model-id").value.trim() || null,
        }),
      });
      box.className = `alert ${res.ok ? "alert-success" : "alert-error"}`;
      box.textContent = `${res.ok ? "OK" : "FAIL"} (${res.latency_ms} ms): ${res.message}`;
    });

    document.getElementById("key-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const res = await apiFetch("/api/admin/config/api-key", {
        method: "POST",
        body: JSON.stringify({
          provider_id: document.getElementById("key-provider").value,
          key_or_url: document.getElementById("key-val").value.trim(),
        }),
      });
      notify(res.message, res.success ? "success" : "error");
      await renderModelsPing();
    });
  }

  function renderMcpToolEditorHtml(serverId, tool) {
    const cfg = tool.config || {};
    const sid = esc(serverId);
    const tname = esc(tool.name);
    const checked = tool.enabled ? "checked" : "";

    let customFieldsHtml = "";
    if (serverId === "web_search" && tool.name === "web_search") {
      const tl = String(cfg.default_timelimit || "");
      const bk = String(cfg.default_backend || "cascade");
      const regionVal = (!cfg.default_region || cfg.default_region === "wt-wt") ? "us-en" : cfg.default_region;
      customFieldsHtml = `
        <label>Default Max Results
          <input type="number" min="1" max="10" data-tool-field="default_max_results" value="${esc(cfg.default_max_results ?? 5)}" />
        </label>
        <label>Max Results Cap
          <input type="number" min="1" max="10" data-tool-field="max_results_cap" value="${esc(cfg.max_results_cap ?? 10)}" />
        </label>
        <label>Default Region
          <input type="text" data-tool-field="default_region" value="${esc(regionVal)}" placeholder="us-en" />
        </label>
        <label>Default Backend
          <select data-tool-field="default_backend">
            <option value="cascade" ${bk === "cascade" ? "selected" : ""}>cascade (auto-fallback)</option>
            <option value="yahoo" ${bk === "yahoo" ? "selected" : ""}>yahoo</option>
            <option value="duckduckgo" ${bk === "duckduckgo" ? "selected" : ""}>duckduckgo</option>
            <option value="bing" ${bk === "bing" ? "selected" : ""}>bing</option>
            <option value="auto" ${bk === "auto" ? "selected" : ""}>auto (ddgs default)</option>
          </select>
        </label>
        <label>Default Time Limit
          <select data-tool-field="default_timelimit">
            <option value="" ${tl === "" ? "selected" : ""}>Any time</option>
            <option value="d" ${tl === "d" ? "selected" : ""}>Past Day (d)</option>
            <option value="w" ${tl === "w" ? "selected" : ""}>Past Week (w)</option>
            <option value="m" ${tl === "m" ? "selected" : ""}>Past Month (m)</option>
            <option value="y" ${tl === "y" ? "selected" : ""}>Past Year (y)</option>
          </select>
        </label>
      `;
    } else if (serverId === "web_search" && tool.name === "fetch_webpage") {
      customFieldsHtml = `
        <label>Default Max Chars
          <input type="number" min="500" max="12000" step="100" data-tool-field="default_max_chars" value="${esc(cfg.default_max_chars ?? 4000)}" />
        </label>
        <label>Max Chars Cap
          <input type="number" min="500" max="12000" step="100" data-tool-field="max_chars_cap" value="${esc(cfg.max_chars_cap ?? 12000)}" />
        </label>
      `;
    } else {
      customFieldsHtml = `
        <label style="flex:1;min-width:240px;">Tool Config (JSON)
          <input type="text" data-tool-json="1" value="${esc(JSON.stringify(cfg))}" />
        </label>
      `;
    }

    return `
      <form class="mcp-tool-card" data-mcp-tool-form="1" data-server-id="${sid}" data-tool-name="${tname}">
        <div class="mcp-tool-header">
          <div>
            <strong><code>${tname}</code></strong>
            <div class="small muted">${esc(tool.description || "")}</div>
          </div>
          <label class="small" style="display:flex;align-items:center;gap:6px;font-weight:600;">
            <input type="checkbox" data-tool-enabled="1" ${checked} /> Enabled
          </label>
        </div>
        <div class="inline-form" style="margin-top:8px;margin-bottom:0;">
          ${customFieldsHtml}
          <button type="submit" class="btn btn-secondary btn-sm">Save Tool</button>
        </div>
      </form>
    `;
  }

  async function renderMcpSettings() {
    const servers = await apiFetch("/api/admin/mcp/servers");
    contentEl.innerHTML = `
      <div class="admin-section">
        <h3>Admin MCP Control &amp; Tool Settings</h3>
        <p class="muted small">
          Only administrators can view or edit MCP server policies and per-tool defaults. Only models that support native tool calling receive enabled tools and draft their own tool calls.
        </p>
      </div>
      <div id="mcp-ping-result" class="alert hidden"></div>
      ${servers.map((s) => {
        const modes = new Set(s.allowed_modes || []);
        const allowResearch = modes.has("research") || modes.has("exploration");
        const allowClassroom = modes.has("classroom");
        const srvTimeout = (s.config && s.config.timeout_seconds) ?? 25;
        return `
          <div class="admin-section">
            <div class="mcp-server-header">
              <div>
                <h3 style="margin:0;">${esc(s.name)} <code>${esc(s.server_id)}</code></h3>
                <div class="small muted">${esc(s.description || "")}</div>
              </div>
              <div class="row-actions" style="align-items:center;">
                <span class="pill ${s.enabled ? "pill-ok" : "pill-warn"}">${s.enabled ? "Enabled" : "Disabled"} · ${esc(s.status)}</span>
                <button type="button" class="btn btn-primary btn-sm" data-ping-mcp="${esc(s.server_id)}">Ping MCP</button>
              </div>
            </div>

            <form class="inline-form" data-mcp-server-form="1" data-server-id="${esc(s.server_id)}" style="margin-top:12px;">
              <label style="flex-direction:row;align-items:center;gap:6px;padding:6px 0;">
                <input type="checkbox" data-srv-enabled="1" ${s.enabled ? "checked" : ""} /> Server Enabled
              </label>
              <label style="flex-direction:row;align-items:center;gap:6px;padding:6px 0;">
                <input type="checkbox" data-srv-mode="research" ${allowResearch ? "checked" : ""} /> Research Mode
              </label>
              <label style="flex-direction:row;align-items:center;gap:6px;padding:6px 0;">
                <input type="checkbox" data-srv-mode="classroom" ${allowClassroom ? "checked" : ""} /> Classroom Mode
              </label>
              <label>Max Tool Rounds
                <input type="number" min="1" max="8" data-srv-rounds="1" value="${esc(s.max_tool_rounds ?? 4)}" style="width:90px;" />
              </label>
              <label>Timeout (sec)
                <input type="number" min="5" max="120" data-srv-timeout="1" value="${esc(srvTimeout)}" style="width:90px;" />
              </label>
              <button type="submit" class="btn btn-primary btn-sm">Save Server Settings</button>
            </form>

            <h4 style="margin:12px 0 8px;font-size:13px;">Tools (${(s.tools || []).length})</h4>
            <div style="display:flex;flex-direction:column;gap:8px;">
              ${(s.tools || []).map((t) => renderMcpToolEditorHtml(s.server_id, t)).join("")}
            </div>
          </div>
        `;
      }).join("")}
    `;

    contentEl.querySelectorAll("[data-ping-mcp]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const sid = btn.dataset.pingMcp;
        const box = document.getElementById("mcp-ping-result");
        box.className = "alert alert-info";
        box.textContent = `Pinging MCP '${sid}'...`;
        box.classList.remove("hidden");
        const res = await apiFetch(`/api/admin/mcp/${encodeURIComponent(sid)}/ping`, { method: "POST" });
        await renderMcpSettings();
        const refreshed = document.getElementById("mcp-ping-result");
        if (refreshed) {
          refreshed.className = `alert ${res.ok ? "alert-success" : "alert-error"}`;
          refreshed.textContent = `[${sid}] ${res.ok ? "OK" : "FAIL"} (${res.latency_ms} ms): ${res.message}`;
          refreshed.classList.remove("hidden");
        }
      });
    });

    contentEl.querySelectorAll("[data-mcp-server-form]").forEach((form) => {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const sid = form.dataset.serverId;
        const enabled = Boolean(form.querySelector("[data-srv-enabled]")?.checked);
        const allowed_modes = [];
        if (form.querySelector('[data-srv-mode="research"]')?.checked) {
          allowed_modes.push("research", "exploration");
        }
        if (form.querySelector('[data-srv-mode="classroom"]')?.checked) {
          allowed_modes.push("classroom");
        }
        const max_tool_rounds = Number(form.querySelector("[data-srv-rounds]")?.value || 4);
        const timeout_seconds = Number(form.querySelector("[data-srv-timeout]")?.value || 25);
        await apiFetch(`/api/admin/mcp/servers/${encodeURIComponent(sid)}`, {
          method: "PATCH",
          body: JSON.stringify({
            enabled,
            allowed_modes,
            max_tool_rounds,
            config: { timeout_seconds },
          }),
        });
        notify(`Saved MCP server settings for '${sid}'.`, "success");
        await renderMcpSettings();
      });
    });

    contentEl.querySelectorAll("[data-mcp-tool-form]").forEach((form) => {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const sid = form.dataset.serverId;
        const tname = form.dataset.toolName;
        const enabled = Boolean(form.querySelector("[data-tool-enabled]")?.checked);
        let config = {};
        const jsonInput = form.querySelector("[data-tool-json]");
        if (jsonInput) {
          try {
            config = JSON.parse(jsonInput.value || "{}");
          } catch {
            notify("Invalid JSON in tool config.", "error");
            return;
          }
        } else {
          form.querySelectorAll("[data-tool-field]").forEach((inp) => {
            const k = inp.dataset.toolField;
            config[k] = inp.type === "number" ? Number(inp.value) : inp.value;
          });
        }
        await apiFetch(`/api/admin/mcp/servers/${encodeURIComponent(sid)}/tools/${encodeURIComponent(tname)}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled, config }),
        });
        notify(`Saved tool settings for '${sid}:${tname}'.`, "success");
        await renderMcpSettings();
      });
    });
  }

  async function renderAuditLogs() {
    const logs = await apiFetch("/api/admin/audit-logs?limit=150");
    contentEl.innerHTML = `
      <div class="admin-section">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
          <h3 style="margin:0;">Audit Logs (Web + Root CLI)</h3>
          <button type="button" id="refresh-audit-btn" class="btn btn-secondary btn-sm">Refresh</button>
        </div>
        <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>ID</th><th>Timestamp</th><th>Source</th><th>Actor</th><th>Action</th><th>Target</th><th>Details</th></tr></thead>
          <tbody>
            ${logs.map((l) => `
              <tr>
                <td>${l.id}</td>
                <td class="small audit-nowrap">${esc((l.timestamp || "").slice(0, 19))}</td>
                <td><span class="pill">${esc(l.source)}</span></td>
                <td class="small audit-nowrap">${esc(l.actor_email || l.actor_id)} (L${esc(l.actor_level)})</td>
                <td class="audit-nowrap"><code>${esc(l.action)}</code></td>
                <td class="small">${esc(l.target_type || "-")}:${esc(l.target_id || "-")}</td>
                <td class="small audit-details-cell"><code>${esc(JSON.stringify(l.details || {}))}</code></td>
              </tr>
            `).join("")}
          </tbody>
        </table>
        </div>
      </div>
    `;
    document.getElementById("refresh-audit-btn").addEventListener("click", renderAuditLogs);
  }

  return { refresh: renderCurrent };
}
