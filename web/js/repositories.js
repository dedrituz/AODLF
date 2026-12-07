import { apiFetch } from "./api.js?v=0.4.3";
import { esc, formatBytes, showConfirmModal, showContextMenu, showFormModal } from "./shell.js?v=0.4.3";

const PLUS_SVG = `<svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M6 1.5v9M1.5 6h9" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`;

export function initRepositoriesModule({ onUrlChange } = {}) {
  const homeEl = document.getElementById("repos-home-view");
  const detailEl = document.getElementById("repo-detail-view");
  let activeSubtab = "resources"; // "resources" | "sharing"
  let currentSort = "name_asc";

  function sortReposList(repos) {
    const arr = [...repos];
    arr.sort((a, b) => {
      if (currentSort === "name_asc") return (a.name || "").localeCompare(b.name || "", undefined, { sensitivity: "base" });
      if (currentSort === "name_desc") return (b.name || "").localeCompare(a.name || "", undefined, { sensitivity: "base" });
      if (currentSort === "newest") return (b.created_at || "").localeCompare(a.created_at || "");
      if (currentSort === "oldest") return (a.created_at || "").localeCompare(b.created_at || "");
      if (currentSort === "updated_desc") return (b.updated_at || "").localeCompare(a.updated_at || "");
      return 0;
    });
    return arr;
  }

  async function promptCreateRepository() {
    const res = await showFormModal({
      title: "Create Repository",
      submitLabel: "Create Repository",
      fields: [
        { name: "name", label: "Repository Name", required: true, placeholder: "e.g. CS101 Lecture Archive" },
        { name: "description", label: "Description", type: "textarea", rows: 2, placeholder: "Optional description" },
        {
          name: "sensitivity",
          label: "Sensitivity",
          type: "select",
          value: "restricted",
          options: [
            { value: "restricted", label: "Restricted (Org/Internal)" },
            { value: "general", label: "General (Educational)" },
          ],
        },
      ],
    });
    if (!res || !res.name.trim()) return null;
    const created = await apiFetch("/api/repositories", {
      method: "POST",
      body: JSON.stringify({
        name: res.name.trim(),
        description: (res.description || "").trim(),
        sensitivity: res.sensitivity,
      }),
    });
    await renderHome();
    return created;
  }

  async function renderHome() {
    if (onUrlChange) onUrlChange("/repositories");
    detailEl.classList.add("hidden");
    homeEl.classList.remove("hidden");
    const rawRepos = await apiFetch("/api/repositories");
    const repos = sortReposList(rawRepos);

    let bodyHtml = "";
    if (repos.length === 0) {
      bodyHtml = `
        <div class="classrooms-empty-card">
          <h3>No Repositories Yet</h3>
          <p class="muted">Create a shared resource collection to index documents once and reuse them across Classrooms and Chats.</p>
          <div class="row-actions" style="justify-content:center;margin-top:16px;">
            <button type="button" id="empty-create-repo-btn" class="btn btn-primary btn-create-plus" title="Create a new shared repository">
              <span class="plus-icon">${PLUS_SVG}</span> Create Repository
            </button>
          </div>
        </div>
      `;
    } else {
      bodyHtml = `
        <div class="classrooms-grid">
          ${repos
            .map((r) => `
              <div class="classroom-card" data-open-repo="${esc(r.id)}" title="${esc(`${r.name} (${r.permission}, ${r.sensitivity}) · ${r.item_count || 0} files (Right-click for quick actions)`)}">
                <div class="classroom-card-header">
                  <h3 class="classroom-card-title">📦 ${esc(r.name)}</h3>
                  <span class="pill">${esc(r.permission)}</span>
                </div>
                <div class="small muted">${esc(r.description || "No description")}</div>
                <div class="classroom-card-meta">
                  <span class="pill">${esc(r.sensitivity)}</span>
                  <span class="pill">${r.is_org_repo ? "Org/Lead" : "Member"}</span>
                </div>
                <div class="classroom-card-meta">
                  <span>${r.item_count || 0} files</span>
                  <span>· ${r.linked_classroom_count || 0} linked classrooms</span>
                </div>
              </div>
            `)
            .join("")}
        </div>
      `;
    }

    homeEl.innerHTML = `
      <div class="classrooms-topbar">
        <div>
          <h2>Repositories</h2>
          <div class="small muted">Shared resource collections indexed once and reusable across Classrooms and Chats</div>
        </div>
        <div class="row-actions">
          <div class="sort-filter-bar">
            <label class="small muted">Sort:
              <select id="repos-sort-select" class="compact-select">
                <option value="name_asc" ${currentSort === "name_asc" ? "selected" : ""}>Name (A–Z)</option>
                <option value="name_desc" ${currentSort === "name_desc" ? "selected" : ""}>Name (Z–A)</option>
                <option value="newest" ${currentSort === "newest" ? "selected" : ""}>Newest</option>
                <option value="oldest" ${currentSort === "oldest" ? "selected" : ""}>Oldest</option>
                <option value="updated_desc" ${currentSort === "updated_desc" ? "selected" : ""}>Recently Updated</option>
              </select>
            </label>
          </div>
          <button type="button" id="home-create-repo-btn" class="btn btn-primary btn-create-plus" title="Create a new shared repository">
            <span class="plus-icon">${PLUS_SVG}</span> Create Repository
          </button>
        </div>
      </div>
      ${bodyHtml}
    `;

    const sortSel = document.getElementById("repos-sort-select");
    if (sortSel) {
      sortSel.addEventListener("change", () => {
        currentSort = sortSel.value;
        renderHome();
      });
    }

    document.getElementById("home-create-repo-btn").addEventListener("click", promptCreateRepository);
    const emptyBtn = document.getElementById("empty-create-repo-btn");
    if (emptyBtn) emptyBtn.addEventListener("click", promptCreateRepository);

    const repoMap = new Map(repos.map((r) => [r.id, r]));
    homeEl.querySelectorAll("[data-open-repo]").forEach((card) => {
      card.addEventListener("click", () => openRepository(card.dataset.openRepo));
      card.addEventListener("contextmenu", (e) => {
        const rid = card.dataset.openRepo;
        const r = repoMap.get(rid);
        const items = [
          { label: "Open Repository", icon: "📦", onClick: () => openRepository(rid) },
          {
            label: "Copy Repository Link",
            icon: "🔗",
            onClick: () => navigator.clipboard?.writeText(`${window.location.origin}/repositories/${encodeURIComponent(rid)}`).catch(() => {}),
          },
        ];
        if (r && r.permission === "owner") {
          items.push({ separator: true });
          items.push({
            label: "Delete Repository",
            icon: "🗑",
            danger: true,
            onClick: async () => {
              const ok = await showConfirmModal({
                title: "Delete Repository",
                message: `Permanently delete repository '${r.name}' and all its indexed files?`,
                confirmLabel: "Delete Repository",
                danger: true,
              });
              if (!ok) return;
              await apiFetch(`/api/repositories/${encodeURIComponent(rid)}`, { method: "DELETE" });
              await renderHome();
            },
          });
        }
        showContextMenu(e, items);
      });
    });
  }

  async function openRepository(repoId) {
    if (onUrlChange) onUrlChange(`/repositories/${encodeURIComponent(repoId)}`);
    homeEl.classList.add("hidden");
    detailEl.classList.remove("hidden");

    const data = await apiFetch(`/api/repositories/${encodeURIComponent(repoId)}`);
    const r = data.repository;
    const perm = data.permission;
    const canEdit = perm === "owner" || perm === "edit";
    const isOwner = perm === "owner";

    detailEl.innerHTML = `
      <div class="classroom-detail-header">
        <div>
          <div class="row-actions" style="margin-bottom:8px;">
            <button type="button" id="repo-back-btn" class="btn btn-secondary btn-sm">← All Repositories</button>
            <span class="pill">${esc(perm)}</span>
            <span class="pill">${esc(r.sensitivity)}</span>
            <span class="pill">${r.is_org_repo ? "Org/Lead" : "Member"}</span>
          </div>
          <h2 style="margin:0 0 4px;">📦 ${esc(r.name)}</h2>
          <div class="small muted">${esc(r.description || "No description")}</div>
        </div>
        <div class="row-actions">
          ${isOwner ? `<button type="button" id="repo-edit-btn" class="btn btn-secondary btn-sm">Edit Details</button>` : ""}
          ${isOwner ? `<button type="button" id="repo-del-btn" class="btn btn-danger btn-sm">Delete Repository</button>` : ""}
        </div>
      </div>

      <div class="tab-row">
        <button type="button" class="tab-btn ${activeSubtab === "resources" ? "active" : ""}" data-repo-tab="resources">Files (${data.resources.length})</button>
        ${isOwner ? `<button type="button" class="tab-btn ${activeSubtab === "sharing" ? "active" : ""}" data-repo-tab="sharing">Sharing &amp; Permissions (${data.permissions.length})</button>` : ""}
      </div>

      <div id="repo-tab-body"></div>
    `;

    document.getElementById("repo-back-btn").addEventListener("click", renderHome);

    const editBtn = document.getElementById("repo-edit-btn");
    if (editBtn) {
      editBtn.addEventListener("click", async () => {
        const res = await showFormModal({
          title: "Edit Repository",
          submitLabel: "Save Changes",
          fields: [
            { name: "name", label: "Repository Name", value: r.name, required: true },
            { name: "description", label: "Description", type: "textarea", rows: 2, value: r.description || "" },
            {
              name: "sensitivity",
              label: "Sensitivity",
              type: "select",
              value: r.sensitivity,
              options: [
                { value: "restricted", label: "Restricted (Org/Internal)" },
                { value: "general", label: "General (Educational)" },
              ],
            },
          ],
        });
        if (!res) return;
        await apiFetch(`/api/repositories/${encodeURIComponent(repoId)}`, {
          method: "PATCH",
          body: JSON.stringify(res),
        });
        await openRepository(repoId);
      });
    }

    const delBtn = document.getElementById("repo-del-btn");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        const ok = await showConfirmModal({
          title: "Delete Repository",
          message: `Permanently delete repository '${r.name}' and all its indexed files?`,
          confirmLabel: "Delete Repository",
          danger: true,
        });
        if (!ok) return;
        await apiFetch(`/api/repositories/${encodeURIComponent(repoId)}`, { method: "DELETE" });
        await renderHome();
      });
    }

    detailEl.querySelectorAll("[data-repo-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeSubtab = btn.dataset.repoTab;
        openRepository(repoId);
      });
    });

    const bodyEl = document.getElementById("repo-tab-body");

    if (activeSubtab === "resources" || !isOwner) {
      bodyEl.innerHTML = `
        ${canEdit ? `
          <div class="admin-section">
            <h3>Upload &amp; Index Resource (Indexed Once)</h3>
            <input type="file" id="repo-file-input" class="hidden"
              accept=".pdf,.docx,.txt,.md,.json,.csv,.py,.html,.js,.ts,.c,.cpp,.rs,.go,.yaml,.yml,.png,.jpg,.jpeg,.webp,.bmp,.gif,.tiff" />
            <div class="row-actions" style="align-items:center;">
              <label class="small" style="display:flex;align-items:center;gap:6px;">
                Visibility:
                <select id="repo-upload-vis">
                  <option value="visible">Visible to Viewers</option>
                  <option value="hidden">Hidden (Editors/Owner Only)</option>
                </select>
              </label>
              <button type="button" id="repo-upload-btn" class="btn btn-primary btn-sm">📎 Choose File &amp; Upload</button>
            </div>
            <div id="repo-resource-status" class="alert alert-info hidden" style="margin-top:10px;"></div>
          </div>
        ` : `<div id="repo-resource-status" class="alert alert-info hidden" style="margin-bottom:10px;"></div>`}
        <div class="admin-section">
          <h3>Repository Files</h3>
          ${data.resources.length === 0 ? `<p class="muted">No files uploaded to this repository yet.</p>` : `
            <table class="data-table">
              <thead><tr><th>File</th><th>Size</th><th>RAG Status</th><th>Visibility</th>${canEdit ? "<th>Actions</th>" : ""}</tr></thead>
              <tbody>
                ${data.resources.map((f) => `
                  <tr>
                    <td>${esc(f.original_filename)}</td>
                    <td class="small">${esc(formatBytes(f.size_bytes))}</td>
                    <td><span class="chip-tag ${f.rag_indexed ? "chip-tag-rag" : ""}">${f.rag_indexed ? "Indexed" : "Pending"}</span></td>
                    <td><span class="chip-tag ${f.visibility === "hidden" ? "chip-tag-hidden" : "chip-tag-rag"}">${esc(f.visibility)}</span></td>
                    ${canEdit ? `
                      <td>
                        <div class="row-actions">
                          <button type="button" class="btn btn-secondary btn-sm" data-repo-vis="${esc(f.id)}" data-cur="${esc(f.visibility)}">
                            ${f.visibility === "visible" ? "Hide" : "Make Visible"}
                          </button>
                          <button type="button" class="btn btn-danger btn-sm" data-repo-del-file="${esc(f.id)}">Delete</button>
                        </div>
                      </td>
                    ` : ""}
                  </tr>
                `).join("")}
              </tbody>
            </table>
          `}
        </div>
      `;

      if (canEdit) {
        const fInput = document.getElementById("repo-file-input");
        const uploadBtn = document.getElementById("repo-upload-btn");
        const statusEl = document.getElementById("repo-resource-status");
        const setStatus = (msg, tone = "info") => {
          if (!statusEl) return;
          if (!msg) {
            statusEl.classList.add("hidden");
            statusEl.textContent = "";
            return;
          }
          statusEl.className = `alert alert-${tone}`;
          statusEl.textContent = msg;
        };

        uploadBtn.addEventListener("click", () => {
          fInput.value = "";
          fInput.click();
        });
        fInput.addEventListener("change", async () => {
          if (!fInput.files || !fInput.files.length) return;
          const file = fInput.files[0];
          const origText = uploadBtn.textContent;
          uploadBtn.disabled = true;
          uploadBtn.textContent = "Uploading & Indexing...";
          setStatus(`Uploading '${file.name}' and indexing into repository RAG...`, "info");
          try {
            const fd = new FormData();
            fd.append("file", file);
            fd.append("visibility", document.getElementById("repo-upload-vis").value);
            await apiFetch(`/api/repositories/${encodeURIComponent(repoId)}/attachments`, {
              method: "POST",
              body: fd,
            });
            await openRepository(repoId);
          } catch (err) {
            setStatus(`Upload failed: ${err.message}`, "error");
            uploadBtn.disabled = false;
            uploadBtn.textContent = origText;
          }
        });

        bodyEl.querySelectorAll("[data-repo-vis]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const nextVis = btn.dataset.cur === "visible" ? "hidden" : "visible";
            const origText = btn.textContent;
            btn.disabled = true;
            btn.textContent = "Updating...";
            setStatus(`Changing file visibility to ${nextVis}...`, "info");
            try {
              await apiFetch(`/api/repositories/${encodeURIComponent(repoId)}/attachments/${encodeURIComponent(btn.dataset.repoVis)}`, {
                method: "PATCH",
                body: JSON.stringify({ visibility: nextVis }),
              });
              await openRepository(repoId);
            } catch (err) {
              setStatus(`Visibility update failed: ${err.message}`, "error");
              btn.disabled = false;
              btn.textContent = origText;
            }
          });
        });

        bodyEl.querySelectorAll("[data-repo-del-file]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const ok = await showConfirmModal({
              title: "Delete File",
              message: "Remove this file from the repository and its shared RAG index?",
              confirmLabel: "Delete",
              danger: true,
            });
            if (!ok) return;
            const origText = btn.textContent;
            btn.disabled = true;
            btn.textContent = "Deleting...";
            setStatus("Deleting file and updating RAG index...", "info");
            try {
              await apiFetch(`/api/repositories/${encodeURIComponent(repoId)}/attachments/${encodeURIComponent(btn.dataset.repoDelFile)}`, {
                method: "DELETE",
              });
              await openRepository(repoId);
            } catch (err) {
              setStatus(`Delete failed: ${err.message}`, "error");
              btn.disabled = false;
              btn.textContent = origText;
            }
          });
        });
      }
    } else if (activeSubtab === "sharing" && isOwner) {
      bodyEl.innerHTML = `
        <div class="admin-section">
          <h3>Share Repository by Email</h3>
          <form id="repo-share-form" class="inline-form">
            <label>User Email <input type="email" id="rs-email" required /></label>
            <label>Permission
              <select id="rs-perm">
                <option value="view" selected>View (Read &amp; Link)</option>
                <option value="edit">Edit (Upload &amp; Manage Files)</option>
              </select>
            </label>
            <button type="submit" class="btn btn-primary btn-sm">Grant Access</button>
          </form>
        </div>
        <div class="admin-section">
          <h3>Access List</h3>
          <table class="data-table">
            <thead><tr><th>Name</th><th>Email</th><th>Permission</th><th>Action</th></tr></thead>
            <tbody>
              ${data.permissions.map((p) => `
                <tr>
                  <td>${esc(p.display_name)}</td>
                  <td>${esc(p.email)}</td>
                  <td><span class="pill">${esc(p.permission)}</span></td>
                  <td>
                    ${p.permission === "owner" ? "—" : `<button type="button" class="btn btn-danger btn-sm" data-rev-perm="${esc(p.user_id)}">Revoke</button>`}
                  </td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      `;

      document.getElementById("repo-share-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await apiFetch(`/api/repositories/${encodeURIComponent(repoId)}/permissions`, {
            method: "POST",
            body: JSON.stringify({
              email: document.getElementById("rs-email").value.trim(),
              permission: document.getElementById("rs-perm").value,
            }),
          });
          await openRepository(repoId);
        } catch (err) {
          alert(err.message);
        }
      });

      bodyEl.querySelectorAll("[data-rev-perm]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await apiFetch(`/api/repositories/${encodeURIComponent(repoId)}/permissions/${encodeURIComponent(btn.dataset.revPerm)}`, {
            method: "DELETE",
          });
          await openRepository(repoId);
        });
      });
    }
  }

  return { renderHome, openRepository };
}
