import { apiFetch } from "./api.js";
import { esc, formatBytes, showConfirmModal, showFormModal } from "./shell.js";

export function initClassroomModule({ onOpenChat, onClassroomsChanged, onUrlChange }) {
  const homeEl = document.getElementById("classrooms-home-view");
  const detailEl = document.getElementById("classroom-detail-view");

  let activeClassroomId = null;
  let activeSubtab = "channel"; // "channel" | "chats" | "resources" | "repos" | "members"

  function hideViews() {
    homeEl.classList.add("hidden");
    detailEl.classList.add("hidden");
  }

  async function promptCreateClassroom(workspaces = []) {
    const res = await showFormModal({
      title: "Create Classroom",
      submitLabel: "Create Classroom",
      fields: [
        { name: "name", label: "Classroom Name", required: true, placeholder: "e.g. Algorithms 101" },
        { name: "description", label: "Description (optional)", type: "textarea", rows: 2 },
      ],
    });
    if (!res || !res.name.trim()) return null;
    const created = await apiFetch("/api/classrooms", {
      method: "POST",
      body: JSON.stringify({ name: res.name.trim(), description: (res.description || "").trim() }),
    });
    if (onClassroomsChanged) await onClassroomsChanged();
    await openClassroom(created.id, workspaces);
    return created;
  }

  async function promptJoinClassroom(workspaces = []) {
    const res = await showFormModal({
      title: "Join Classroom",
      submitLabel: "Join",
      fields: [
        { name: "join_code", label: "Classroom Join Code", required: true, placeholder: "8-character code" },
      ],
    });
    if (!res || !res.join_code.trim()) return null;
    try {
      const joined = await apiFetch("/api/classrooms/join", {
        method: "POST",
        body: JSON.stringify({ join_code: res.join_code.trim() }),
      });
      if (onClassroomsChanged) await onClassroomsChanged();
      await openClassroom(joined.id, workspaces);
      return joined;
    } catch (err) {
      alert(err.message);
      return null;
    }
  }

  function renderHome(classrooms = [], workspaces = []) {
    activeClassroomId = null;
    if (onUrlChange) onUrlChange("/classroom");
    detailEl.classList.add("hidden");
    homeEl.classList.remove("hidden");

    const wsMap = new Map(workspaces.map((w) => [w.id, w.name]));

    let bodyHtml = "";
    if (classrooms.length === 0) {
      bodyHtml = `
        <div class="classrooms-empty-card">
          <h3>No Classrooms Yet</h3>
          <p class="muted">Create a classroom to organize course materials, Main Channel notices, and grounded classroom chats—or join one with a code.</p>
          <div class="row-actions" style="justify-content:center;margin-top:16px;">
            <button type="button" id="empty-create-classroom-btn" class="btn btn-primary btn-create-plus">
              <span class="plus-icon">+</span> Create Classroom
            </button>
            <button type="button" id="empty-join-classroom-btn" class="btn btn-secondary">Join with Code</button>
          </div>
        </div>
      `;
    } else {
      bodyHtml = `
        <div class="classrooms-grid">
          ${classrooms
            .map((cr) => {
              const wsName = cr.workspace_id ? wsMap.get(cr.workspace_id) : null;
              const typeBadge = cr.is_official ? "Official" : "Personal";
              return `
                <div class="classroom-card" data-open-classroom="${esc(cr.id)}">
                  <div class="classroom-card-header">
                    <h3 class="classroom-card-title">🏫 ${esc(cr.name)}</h3>
                    <span class="pill pill-classroom">${esc(cr.member_role)}</span>
                  </div>
                  <div class="small muted">${esc(cr.description || "No description")}</div>
                  <div class="classroom-card-meta">
                    <span class="pill">${typeBadge}</span>
                    ${wsName ? `<span class="pill">📁 ${esc(wsName)}</span>` : `<span class="pill">Unassigned</span>`}
                  </div>
                  <div class="classroom-card-meta">
                    <span>${cr.member_count || 1} members</span>
                    <span>· ${cr.resource_count || 0} resources</span>
                    <span>· ${cr.chat_count || 0} chats</span>
                  </div>
                </div>
              `;
            })
            .join("")}
        </div>
      `;
    }

    homeEl.innerHTML = `
      <div class="classrooms-topbar">
        <div>
          <h2>Classrooms</h2>
          <div class="small muted">All classrooms you participate in across all workspaces</div>
        </div>
        <div class="row-actions">
          <button type="button" id="home-create-classroom-btn" class="btn btn-primary btn-create-plus">
            <span class="plus-icon">+</span> Create Classroom
          </button>
          <button type="button" id="home-join-classroom-btn" class="btn btn-secondary">Join with Code</button>
        </div>
      </div>
      ${bodyHtml}
    `;

    document.getElementById("home-create-classroom-btn").addEventListener("click", () => promptCreateClassroom(workspaces));
    document.getElementById("home-join-classroom-btn").addEventListener("click", () => promptJoinClassroom(workspaces));

    const emptyCreate = document.getElementById("empty-create-classroom-btn");
    if (emptyCreate) emptyCreate.addEventListener("click", () => promptCreateClassroom(workspaces));
    const emptyJoin = document.getElementById("empty-join-classroom-btn");
    if (emptyJoin) emptyJoin.addEventListener("click", () => promptJoinClassroom(workspaces));

    homeEl.querySelectorAll("[data-open-classroom]").forEach((card) => {
      card.addEventListener("click", () => openClassroom(card.dataset.openClassroom, workspaces));
    });
  }

  async function createClassroomChat(classroomId) {
    const created = await apiFetch("/api/chats", {
      method: "POST",
      body: JSON.stringify({
        title: "New Classroom Chat",
        mode: "classroom",
        classroom_id: classroomId,
      }),
    });
    if (onClassroomsChanged) await onClassroomsChanged();
    if (onOpenChat) await onOpenChat(created.id);
  }

  async function openClassroom(classroomId, workspaces = []) {
    activeClassroomId = classroomId;
    if (onUrlChange) onUrlChange(`/classroom/${encodeURIComponent(classroomId)}`);
    homeEl.classList.add("hidden");
    detailEl.classList.remove("hidden");

    const [data, linkedRepos] = await Promise.all([
      apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}`),
      apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/repositories`),
    ]);
    const cr = data.classroom;
    const mem = data.membership;
    const isManager = mem.member_role === "owner" || mem.member_role === "moderator";
    const isOwner = mem.member_role === "owner";

    detailEl.innerHTML = `
      <div class="classroom-detail-header">
        <div>
          <div class="row-actions" style="margin-bottom:8px;">
            <button type="button" id="cr-back-home-btn" class="btn btn-secondary btn-sm">← All Classrooms</button>
            <span class="pill pill-classroom">${esc(mem.member_role)}</span>
            <span class="pill">${cr.is_official ? "Official" : "Personal"}</span>
            ${cr.join_code ? `<span class="pill">Join Code: <strong>${esc(cr.join_code)}</strong></span>` : ""}
          </div>
          <h2 style="margin:0 0 4px;">🏫 ${esc(cr.name)}</h2>
          <div class="small muted">${esc(cr.description || "No description")}</div>
        </div>
        <div class="row-actions" style="align-items:center;">
          <label class="small" style="display:flex;align-items:center;gap:6px;">
            Workspace:
            <select id="cr-workspace-select">
              <option value="">Unassigned</option>
              ${workspaces.map((w) => `<option value="${esc(w.id)}" ${mem.workspace_id === w.id ? "selected" : ""}>${esc(w.name)}</option>`).join("")}
            </select>
          </label>
          <button type="button" id="cr-new-chat-btn" class="btn btn-primary btn-sm">+ New Chat</button>
          ${isOwner ? `<button type="button" id="cr-delete-btn" class="btn btn-danger btn-sm">Delete Classroom</button>` : ""}
        </div>
      </div>

      <div class="tab-row">
        <button type="button" class="tab-btn ${activeSubtab === "channel" ? "active" : ""}" data-cr-tab="channel">Main Channel (${data.posts.length})</button>
        <button type="button" class="tab-btn ${activeSubtab === "chats" ? "active" : ""}" data-cr-tab="chats">My Chats (${data.chats.length})</button>
        <button type="button" class="tab-btn ${activeSubtab === "resources" ? "active" : ""}" data-cr-tab="resources">Resources (${data.resources.length})</button>
        <button type="button" class="tab-btn ${activeSubtab === "repos" ? "active" : ""}" data-cr-tab="repos">Repositories (${linkedRepos.length})</button>
        <button type="button" class="tab-btn ${activeSubtab === "members" ? "active" : ""}" data-cr-tab="members">Members (${data.members.length})</button>
      </div>

      <div id="cr-tab-body"></div>
    `;

    document.getElementById("cr-back-home-btn").addEventListener("click", async () => {
      if (onClassroomsChanged) await onClassroomsChanged();
      const cls = await apiFetch("/api/classrooms");
      renderHome(cls, workspaces);
    });

    document.getElementById("cr-new-chat-btn").addEventListener("click", () => createClassroomChat(classroomId));

    document.getElementById("cr-workspace-select").addEventListener("change", async (e) => {
      const val = e.target.value;
      await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/workspace`, {
        method: "PATCH",
        body: JSON.stringify(val ? { workspace_id: val } : { clear_workspace: true }),
      });
      if (onClassroomsChanged) await onClassroomsChanged();
    });

    const delBtn = document.getElementById("cr-delete-btn");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        const ok = await showConfirmModal({
          title: "Delete Classroom",
          message: `Delete classroom '${cr.name}' and all its chats and resources?`,
          confirmLabel: "Delete Classroom",
          danger: true,
        });
        if (!ok) return;
        await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}`, { method: "DELETE" });
        if (onClassroomsChanged) await onClassroomsChanged();
        const cls = await apiFetch("/api/classrooms");
        renderHome(cls, workspaces);
      });
    }

    detailEl.querySelectorAll("[data-cr-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeSubtab = btn.dataset.crTab;
        openClassroom(classroomId, workspaces);
      });
    });

    const bodyEl = document.getElementById("cr-tab-body");

    if (activeSubtab === "channel") {
      bodyEl.innerHTML = `
        ${isManager ? `
          <div class="admin-section">
            <h3>Post to Main Channel</h3>
            <form id="cr-post-form" class="stack-form">
              <input type="text" id="cr-post-title" placeholder="Notice title (optional)" />
              <textarea id="cr-post-content" rows="3" required placeholder="Share an announcement, deadline, or update..."></textarea>
              <div class="row-actions" style="align-items:center;justify-content:space-between;">
                <label class="small" style="flex-direction:row;align-items:center;gap:6px;">
                  <input type="checkbox" id="cr-post-pinned" /> Pin notice
                </label>
                <div class="row-actions">
                  <button type="button" id="cr-ai-draft-btn" class="btn btn-secondary btn-sm">✨ Ask AI to Draft</button>
                  <button type="submit" class="btn btn-primary btn-sm">Publish Post</button>
                </div>
              </div>
            </form>
          </div>
        ` : ""}
        <div>
          ${data.posts.length === 0 ? `<p class="muted">No announcements in the Main Channel yet.</p>` : data.posts.map((p) => `
            <div class="post-card ${p.pinned ? "pinned" : ""}">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
                <div>
                  ${p.pinned ? `<span class="pill">Pinned</span>` : ""}
                  ${p.created_by_ai ? `<span class="pill">AI Drafted</span>` : ""}
                  <strong>${esc(p.title || "Update")}</strong>
                </div>
                <div class="row-actions">
                  <span class="small muted">${esc(p.author_name)} · ${esc((p.created_at || "").slice(0, 16))}</span>
                  ${isManager ? `<button type="button" class="icon-btn" data-del-post="${esc(p.id)}" title="Delete post">✕</button>` : ""}
                </div>
              </div>
              <div style="margin-top:8px;white-space:pre-wrap;">${esc(p.content)}</div>
            </div>
          `).join("")}
        </div>
      `;

      const postForm = document.getElementById("cr-post-form");
      if (postForm) {
        postForm.addEventListener("submit", async (e) => {
          e.preventDefault();
          await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/posts`, {
            method: "POST",
            body: JSON.stringify({
              title: document.getElementById("cr-post-title").value.trim(),
              content: document.getElementById("cr-post-content").value.trim(),
              pinned: document.getElementById("cr-post-pinned").checked,
            }),
          });
          await openClassroom(classroomId, workspaces);
        });

        document.getElementById("cr-ai-draft-btn").addEventListener("click", async () => {
          const modalRes = await showFormModal({
            title: "Ask AI to Draft Main Channel Notice",
            submitLabel: "Generate Draft",
            fields: [
              { name: "instruction", label: "What should the notice cover?", type: "textarea", rows: 3, required: true, placeholder: "e.g. Remind students that assignment 2 is due Friday." },
            ],
          });
          if (!modalRes || !modalRes.instruction.trim()) return;
          try {
            const res = await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/posts/ai-draft`, {
              method: "POST",
              body: JSON.stringify({ instruction: modalRes.instruction.trim(), publish: false }),
            });
            document.getElementById("cr-post-content").value = res.draft || "";
          } catch (err) {
            alert(`AI draft failed: ${err.message}`);
          }
        });
      }

      bodyEl.querySelectorAll("[data-del-post]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/posts/${encodeURIComponent(btn.dataset.delPost)}`, {
            method: "DELETE",
          });
          await openClassroom(classroomId, workspaces);
        });
      });
    } else if (activeSubtab === "chats") {
      bodyEl.innerHTML = `
        <div class="admin-section">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
            <h3 style="margin:0;">Your Chats in This Classroom</h3>
            <button type="button" id="cr-tab-new-chat" class="btn btn-primary btn-sm">+ New Classroom Chat</button>
          </div>
          ${data.chats.length === 0 ? `<p class="muted">No chats in this classroom yet.</p>` : `
            <table class="data-table">
              <thead><tr><th>Title</th><th>Messages</th><th>Updated</th><th>Action</th></tr></thead>
              <tbody>
                ${data.chats.map((c) => `
                  <tr>
                    <td><a href="#" data-open-cr-chat="${esc(c.id)}">${esc(c.title)}</a></td>
                    <td>${c.message_count || 0}</td>
                    <td class="small">${esc((c.updated_at || "").slice(0, 19))}</td>
                    <td><button type="button" class="btn btn-secondary btn-sm" data-open-cr-chat="${esc(c.id)}">Open</button></td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          `}
        </div>
      `;
      document.getElementById("cr-tab-new-chat").addEventListener("click", () => createClassroomChat(classroomId));
      bodyEl.querySelectorAll("[data-open-cr-chat]").forEach((el) => {
        el.addEventListener("click", async (e) => {
          e.preventDefault();
          if (onOpenChat) await onOpenChat(el.dataset.openCrChat);
        });
      });
    } else if (activeSubtab === "resources") {
      bodyEl.innerHTML = `
        ${isManager ? `
          <div class="admin-section">
            <h3>Upload Classroom Resource (Indexed Once)</h3>
            <input type="file" id="cr-resource-file-input" class="hidden"
              accept=".pdf,.docx,.txt,.md,.json,.csv,.py,.html,.js,.ts,.c,.cpp,.rs,.go,.yaml,.yml,.png,.jpg,.jpeg,.webp,.bmp,.gif,.tiff" />
            <div class="row-actions" style="align-items:center;">
              <label class="small" style="display:flex;align-items:center;gap:6px;">
                Visibility:
                <select id="cr-upload-visibility">
                  <option value="visible">Visible to Members</option>
                  <option value="hidden">Hidden (Manager-Only)</option>
                </select>
              </label>
              <button type="button" id="cr-upload-resource-btn" class="btn btn-primary btn-sm">📎 Choose File &amp; Upload</button>
            </div>
          </div>
        ` : ""}
        <div class="admin-section">
          <h3>Classroom Resources</h3>
          ${data.resources.length === 0 ? `<p class="muted">No resources uploaded yet.</p>` : `
            <table class="data-table">
              <thead><tr><th>File</th><th>Size</th><th>RAG</th><th>Visibility</th>${isManager ? "<th>Actions</th>" : ""}</tr></thead>
              <tbody>
                ${data.resources.map((r) => `
                  <tr>
                    <td>${esc(r.original_filename)}</td>
                    <td class="small">${esc(formatBytes(r.size_bytes))}</td>
                    <td><span class="chip-tag ${r.rag_indexed ? "chip-tag-rag" : ""}">${r.rag_indexed ? "Indexed" : "Pending"}</span></td>
                    <td><span class="chip-tag ${r.visibility === "hidden" ? "chip-tag-hidden" : "chip-tag-rag"}">${esc(r.visibility)}</span></td>
                    ${isManager ? `
                      <td>
                        <div class="row-actions">
                          <button type="button" class="btn btn-secondary btn-sm" data-toggle-vis="${esc(r.id)}" data-cur-vis="${esc(r.visibility)}">
                            ${r.visibility === "visible" ? "Hide from Members" : "Make Visible"}
                          </button>
                          <button type="button" class="btn btn-danger btn-sm" data-del-res="${esc(r.id)}">Delete</button>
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

      if (isManager) {
        const resInput = document.getElementById("cr-resource-file-input");
        document.getElementById("cr-upload-resource-btn").addEventListener("click", () => {
          resInput.value = "";
          resInput.click();
        });
        resInput.addEventListener("change", async () => {
          if (!resInput.files || !resInput.files.length) return;
          const fd = new FormData();
          fd.append("file", resInput.files[0]);
          fd.append("visibility", document.getElementById("cr-upload-visibility").value);
          await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/attachments`, {
            method: "POST",
            body: fd,
          });
          if (onClassroomsChanged) await onClassroomsChanged();
          await openClassroom(classroomId, workspaces);
        });

        bodyEl.querySelectorAll("[data-toggle-vis]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const nextVis = btn.dataset.curVis === "visible" ? "hidden" : "visible";
            await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/attachments/${encodeURIComponent(btn.dataset.toggleVis)}`, {
              method: "PATCH",
              body: JSON.stringify({ visibility: nextVis }),
            });
            await openClassroom(classroomId, workspaces);
          });
        });

        bodyEl.querySelectorAll("[data-del-res]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const ok = await showConfirmModal({
              title: "Delete Resource",
              message: "Delete this classroom resource?",
              confirmLabel: "Delete",
              danger: true,
            });
            if (!ok) return;
            await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/attachments/${encodeURIComponent(btn.dataset.delRes)}`, {
              method: "DELETE",
            });
            if (onClassroomsChanged) await onClassroomsChanged();
            await openClassroom(classroomId, workspaces);
          });
        });
      }
    } else if (activeSubtab === "repos") {
      let myRepos = [];
      if (isManager) {
        myRepos = await apiFetch("/api/repositories");
      }
      const linkedIds = new Set(linkedRepos.map((r) => r.id));
      const availableToLink = myRepos.filter((r) => !linkedIds.has(r.id));

      bodyEl.innerHTML = `
        ${isManager ? `
          <div class="admin-section">
            <h3>Link a Shared Repository</h3>
            ${availableToLink.length === 0
              ? `<p class="muted small">No additional repositories available to link. Create one on the <a href="/repositories">Repositories</a> page.</p>`
              : `
                <form id="cr-link-repo-form" class="inline-form">
                  <label>Repository
                    <select id="cr-link-repo-sel">
                      ${availableToLink.map((r) => `<option value="${esc(r.id)}">${esc(r.name)} (${esc(r.sensitivity)})</option>`).join("")}
                    </select>
                  </label>
                  <button type="submit" class="btn btn-primary btn-sm">Link Repository</button>
                </form>
              `}
          </div>
        ` : ""}
        <div class="admin-section">
          <h3>Linked Repositories</h3>
          ${linkedRepos.length === 0 ? `<p class="muted">No repositories linked to this classroom yet.</p>` : `
            <table class="data-table">
              <thead><tr><th>Name</th><th>Sensitivity</th><th>Owner</th>${isManager ? "<th>Action</th>" : ""}</tr></thead>
              <tbody>
                ${linkedRepos.map((r) => `
                  <tr>
                    <td><a href="/repositories/${encodeURIComponent(r.id)}">📦 ${esc(r.name)}</a></td>
                    <td><span class="pill">${esc(r.sensitivity)}</span></td>
                    <td class="small">${esc(r.owner_name || r.owner_email)}</td>
                    ${isManager ? `<td><button type="button" class="btn btn-danger btn-sm" data-unlink-repo="${esc(r.id)}">Unlink</button></td>` : ""}
                  </tr>
                `).join("")}
              </tbody>
            </table>
          `}
        </div>
      `;

      const linkForm = document.getElementById("cr-link-repo-form");
      if (linkForm) {
        linkForm.addEventListener("submit", async (e) => {
          e.preventDefault();
          const rid = document.getElementById("cr-link-repo-sel").value;
          try {
            await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/repositories`, {
              method: "POST",
              body: JSON.stringify({ repository_id: rid }),
            });
            await openClassroom(classroomId, workspaces);
          } catch (err) {
            alert(err.message);
          }
        });
      }

      bodyEl.querySelectorAll("[data-unlink-repo]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/repositories/${encodeURIComponent(btn.dataset.unlinkRepo)}`, {
            method: "DELETE",
          });
          await openClassroom(classroomId, workspaces);
        });
      });
    } else if (activeSubtab === "members") {
      bodyEl.innerHTML = `
        ${isManager ? `
          <div class="admin-section">
            <h3>Add Member by Email</h3>
            <form id="cr-add-member-form" class="inline-form">
              <label>Email <input type="email" id="cr-add-email" required /></label>
              <label>Role
                <select id="cr-add-role">
                  <option value="member" selected>Member</option>
                  <option value="moderator">Moderator</option>
                </select>
              </label>
              <button type="submit" class="btn btn-primary btn-sm">Add</button>
            </form>
          </div>
        ` : ""}
        <div class="admin-section">
          <h3>Participants</h3>
          <table class="data-table">
            <thead><tr><th>Name</th><th>Email</th><th>Classroom Role</th>${isOwner ? "<th>Actions</th>" : ""}</tr></thead>
            <tbody>
              ${data.members.map((m) => `
                <tr>
                  <td>${esc(m.display_name)}</td>
                  <td>${esc(m.email)}</td>
                  <td><span class="pill">${esc(m.member_role)}</span></td>
                  ${isOwner ? `
                    <td>
                      ${m.member_role === "owner" ? "—" : `
                        <div class="row-actions">
                          <button type="button" class="btn btn-secondary btn-sm" data-toggle-role="${esc(m.user_id)}" data-cur-role="${esc(m.member_role)}">
                            ${m.member_role === "moderator" ? "Set Member" : "Make Moderator"}
                          </button>
                          <button type="button" class="btn btn-danger btn-sm" data-rem-mem="${esc(m.user_id)}">Remove</button>
                        </div>
                      `}
                    </td>
                  ` : ""}
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      `;

      const addForm = document.getElementById("cr-add-member-form");
      if (addForm) {
        addForm.addEventListener("submit", async (e) => {
          e.preventDefault();
          try {
            await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/members`, {
              method: "POST",
              body: JSON.stringify({
                email: document.getElementById("cr-add-email").value.trim(),
                member_role: document.getElementById("cr-add-role").value,
              }),
            });
            await openClassroom(classroomId, workspaces);
          } catch (err) {
            alert(err.message);
          }
        });
      }

      bodyEl.querySelectorAll("[data-toggle-role]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const nextRole = btn.dataset.curRole === "moderator" ? "member" : "moderator";
          await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/members/${encodeURIComponent(btn.dataset.toggleRole)}`, {
            method: "PATCH",
            body: JSON.stringify({ member_role: nextRole }),
          });
          await openClassroom(classroomId, workspaces);
        });
      });

      bodyEl.querySelectorAll("[data-rem-mem]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/members/${encodeURIComponent(btn.dataset.remMem)}`, {
            method: "DELETE",
          });
          await openClassroom(classroomId, workspaces);
        });
      });
    }
  }

  return {
    renderHome,
    openClassroom,
    hideViews,
    promptCreateClassroom,
    getActiveClassroomId: () => activeClassroomId,
  };
}
