import { apiFetch, getToken } from "./api.js?v=0.4.3";
import { bindCodeCopyButtons, esc, formatBytes, renderMarkdownSafe, showConfirmModal, showContextMenu, showFormModal } from "./shell.js?v=0.4.3";

const PLUS_SVG = `<svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M6 1.5v9M1.5 6h9" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`;

async function downloadAuthFile(url, fallbackFilename) {
  const token = getToken();
  const res = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    let msg = `Download failed (${res.status})`;
    try {
      const data = await res.json();
      if (data && data.detail) msg = data.detail;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  const blob = await res.blob();
  const disp = res.headers.get("content-disposition") || "";
  const match = disp.match(/filename="([^"]+)"/i);
  const filename = match ? match[1] : fallbackFilename;
  const objUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = objUrl;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
}

export function initClassroomModule({ onOpenChat, onClassroomsChanged, onUrlChange }) {
  const homeEl = document.getElementById("classrooms-home-view");
  const detailEl = document.getElementById("classroom-detail-view");

  let activeClassroomId = null;
  let activeSubtab = "channel"; // "channel" | "chats" | "materials" | "resources" | "repos" | "members"
  let activeMaterialId = null;
  let currentSort = "name_asc";
  let currentRoleFilter = "all"; // "all" | "owned" | "joined"

  function filterAndSortClassrooms(classrooms) {
    let list = [...(classrooms || [])];
    if (currentRoleFilter === "owned") {
      list = list.filter((c) => c.member_role === "owner");
    } else if (currentRoleFilter === "joined") {
      list = list.filter((c) => c.member_role !== "owner");
    }
    list.sort((a, b) => {
      if (currentSort === "name_asc") return (a.name || "").localeCompare(b.name || "", undefined, { sensitivity: "base" });
      if (currentSort === "name_desc") return (b.name || "").localeCompare(a.name || "", undefined, { sensitivity: "base" });
      if (currentSort === "newest") return (b.created_at || "").localeCompare(a.created_at || "");
      if (currentSort === "oldest") return (a.created_at || "").localeCompare(b.created_at || "");
      if (currentSort === "updated_desc") return (b.updated_at || "").localeCompare(a.updated_at || "");
      return 0;
    });
    return list;
  }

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
    const cls = await apiFetch("/api/classrooms");
    renderHome(cls, workspaces);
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

  function renderHome(classrooms = [], workspaces = [], { push = true } = {}) {
    activeClassroomId = null;
    activeMaterialId = null;
    if (push && onUrlChange) onUrlChange("/classroom");
    detailEl.classList.add("hidden");
    homeEl.classList.remove("hidden");

    const wsMap = new Map(workspaces.map((w) => [w.id, w.name]));
    const filteredClassrooms = filterAndSortClassrooms(classrooms);

    let bodyHtml = "";
    if (classrooms.length === 0) {
      bodyHtml = `
        <div class="classrooms-empty-card">
          <h3>No Classrooms Yet</h3>
          <p class="muted">Create a classroom to organize course materials, Main Channel notices, and grounded classroom chats—or join one with a code.</p>
          <div class="row-actions" style="justify-content:center;margin-top:16px;">
            <button type="button" id="empty-create-classroom-btn" class="btn btn-primary btn-create-plus" title="Create a new classroom">
              <span class="plus-icon">${PLUS_SVG}</span> Create Classroom
            </button>
            <button type="button" id="empty-join-classroom-btn" class="btn btn-secondary" title="Join an existing classroom with an 8-character code">Join with Code</button>
          </div>
        </div>
      `;
    } else if (filteredClassrooms.length === 0) {
      bodyHtml = `
        <div class="classrooms-empty-card">
          <h3>No Matching Classrooms</h3>
          <p class="muted">No classrooms match the current "${esc(currentRoleFilter)}" filter.</p>
        </div>
      `;
    } else {
      bodyHtml = `
        <div class="classrooms-grid">
          ${filteredClassrooms
            .map((cr) => {
              const wsName = cr.workspace_id ? wsMap.get(cr.workspace_id) : null;
              const typeBadge = cr.is_official ? "Official" : "Personal";
              const unread = Number(cr.unread_count || 0);
              const notifBadge = unread > 0
                ? `<span class="notif-badge" title="${unread} new item(s) since your last visit">${unread}</span>`
                : "";
              const cardHover = `${cr.name} (${cr.member_role}) · ${cr.member_count || 1} members, ${cr.resource_count || 0} resources, ${cr.chat_count || 0} chats (Right-click for quick actions)`;
              return `
                <div class="classroom-card" data-open-classroom="${esc(cr.id)}" title="${esc(cardHover)}">
                  <div class="classroom-card-header">
                    <h3 class="classroom-card-title">${esc(cr.name)}${notifBadge}</h3>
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
        <div class="row-actions" style="flex-wrap:wrap;">
          <div class="sort-filter-bar">
            <label class="small muted">Show:
              <select id="cr-filter-select" class="compact-select">
                <option value="all" ${currentRoleFilter === "all" ? "selected" : ""}>All</option>
                <option value="owned" ${currentRoleFilter === "owned" ? "selected" : ""}>Owned</option>
                <option value="joined" ${currentRoleFilter === "joined" ? "selected" : ""}>Joined</option>
              </select>
            </label>
            <label class="small muted">Sort:
              <select id="cr-sort-select" class="compact-select">
                <option value="name_asc" ${currentSort === "name_asc" ? "selected" : ""}>Name (A–Z)</option>
                <option value="name_desc" ${currentSort === "name_desc" ? "selected" : ""}>Name (Z–A)</option>
                <option value="newest" ${currentSort === "newest" ? "selected" : ""}>Newest</option>
                <option value="oldest" ${currentSort === "oldest" ? "selected" : ""}>Oldest</option>
                <option value="updated_desc" ${currentSort === "updated_desc" ? "selected" : ""}>Recently Updated</option>
              </select>
            </label>
          </div>
          <button type="button" id="home-create-classroom-btn" class="btn btn-primary btn-create-plus" title="Create a new classroom">
            <span class="plus-icon">${PLUS_SVG}</span> Create Classroom
          </button>
          <button type="button" id="home-join-classroom-btn" class="btn btn-secondary" title="Join an existing classroom with a code">Join with Code</button>
        </div>
      </div>
      ${bodyHtml}
    `;

    document.getElementById("cr-filter-select")?.addEventListener("change", (e) => {
      currentRoleFilter = e.target.value;
      renderHome(classrooms, workspaces, { push: false });
    });
    document.getElementById("cr-sort-select")?.addEventListener("change", (e) => {
      currentSort = e.target.value;
      renderHome(classrooms, workspaces, { push: false });
    });

    document.getElementById("home-create-classroom-btn").addEventListener("click", () => promptCreateClassroom(workspaces));
    document.getElementById("home-join-classroom-btn").addEventListener("click", () => promptJoinClassroom(workspaces));

    const emptyCreate = document.getElementById("empty-create-classroom-btn");
    if (emptyCreate) emptyCreate.addEventListener("click", () => promptCreateClassroom(workspaces));
    const emptyJoin = document.getElementById("empty-join-classroom-btn");
    if (emptyJoin) emptyJoin.addEventListener("click", () => promptJoinClassroom(workspaces));

    const crMap = new Map(classrooms.map((cr) => [cr.id, cr]));
    homeEl.querySelectorAll("[data-open-classroom]").forEach((card) => {
      card.addEventListener("click", () => openClassroom(card.dataset.openClassroom, workspaces));
      card.addEventListener("contextmenu", (e) => {
        const crId = card.dataset.openClassroom;
        const cr = crMap.get(crId);
        const items = [
          { label: "Open Classroom", onClick: () => openClassroom(crId, workspaces) },
          { label: "New Classroom Chat", icon: "+", onClick: () => createClassroomChat(crId) },
        ];
        if (cr && cr.join_code) {
          items.push({
            label: `Copy Join Code (${cr.join_code})`,
            icon: "📋",
            onClick: () => navigator.clipboard?.writeText(cr.join_code).catch(() => {}),
          });
        }
        if (cr && cr.member_role === "owner") {
          items.push({ separator: true });
          items.push({
            label: "Delete Classroom",
            icon: "🗑",
            danger: true,
            onClick: async () => {
              const ok = await showConfirmModal({
                title: "Delete Classroom",
                message: `Delete classroom '${cr.name}' and all its chats and resources?`,
                confirmLabel: "Delete Classroom",
                danger: true,
              });
              if (!ok) return;
              await apiFetch(`/api/classrooms/${encodeURIComponent(crId)}`, { method: "DELETE" });
              if (onClassroomsChanged) await onClassroomsChanged();
              const cls = await apiFetch("/api/classrooms");
              renderHome(cls, workspaces);
            },
          });
        }
        showContextMenu(e, items);
      });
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

  function openAiDraftModal(classroomId) {
    return new Promise((resolve) => {
      const backdrop = document.createElement("div");
      backdrop.className = "modal-backdrop";
      backdrop.innerHTML = `
        <div class="modal-dialog modal-dialog-wide" role="dialog" aria-modal="true" aria-labelledby="ai-draft-modal-title">
          <div class="modal-header">
            <h3 id="ai-draft-modal-title">✨ Ask AI to Draft Main Channel Notice</h3>
            <button type="button" class="icon-btn" data-draft-cancel title="Close">✕</button>
          </div>
          <p class="small muted" style="margin:0 0 10px;">
            Uses the simplest available model to generate both a concise title and notice content.
          </p>
          <form class="stack-form" id="ai-draft-form">
            <label>
              <span>What should the notice cover?</span>
              <textarea id="ai-draft-instruction" rows="3" required placeholder="e.g. Remind students that assignment 2 is due Friday at 5 PM and office hours are Thursday."></textarea>
            </label>
            <div id="ai-draft-error" class="alert alert-error hidden" style="margin:0;"></div>
            <div id="ai-draft-preview" class="ai-draft-preview hidden">
              <div class="ai-draft-preview-header">
                <strong class="small">Generated Preview</strong>
                <span id="ai-draft-model-pill" class="pill small"></span>
              </div>
              <label>
                <span>Generated Title</span>
                <input type="text" id="ai-draft-out-title" placeholder="Generated notice title" />
              </label>
              <label>
                <span>Generated Notice</span>
                <textarea id="ai-draft-out-content" rows="5" placeholder="Generated notice content"></textarea>
              </label>
            </div>
            <div class="modal-actions">
              <button type="button" class="btn btn-secondary btn-sm" data-draft-cancel>Cancel</button>
              <button type="button" class="btn btn-secondary btn-sm hidden" id="ai-draft-regen-btn" title="Generate a fresh draft">Regenerate</button>
              <button type="submit" class="btn btn-primary btn-sm" id="ai-draft-action-btn">Generate Draft</button>
            </div>
          </form>
        </div>
      `;
      document.body.appendChild(backdrop);

      const instructionEl = backdrop.querySelector("#ai-draft-instruction");
      const errorEl = backdrop.querySelector("#ai-draft-error");
      const previewEl = backdrop.querySelector("#ai-draft-preview");
      const modelPillEl = backdrop.querySelector("#ai-draft-model-pill");
      const outTitleEl = backdrop.querySelector("#ai-draft-out-title");
      const outContentEl = backdrop.querySelector("#ai-draft-out-content");
      const regenBtn = backdrop.querySelector("#ai-draft-regen-btn");
      const actionBtn = backdrop.querySelector("#ai-draft-action-btn");
      const formEl = backdrop.querySelector("#ai-draft-form");

      let phase = "idle"; // "idle" | "loading" | "ready"
      if (instructionEl) instructionEl.focus();

      const cleanup = (val) => {
        backdrop.remove();
        resolve(val);
      };

      const setError = (msg) => {
        if (!msg) {
          errorEl.classList.add("hidden");
          errorEl.textContent = "";
        } else {
          errorEl.textContent = msg;
          errorEl.classList.remove("hidden");
        }
      };

      async function runGeneration() {
        const instr = instructionEl.value.trim();
        if (!instr) {
          instructionEl.focus();
          return;
        }
        phase = "loading";
        setError("");
        actionBtn.textContent = "Please wait...";
        actionBtn.disabled = true;
        regenBtn.disabled = true;
        instructionEl.disabled = true;

        try {
          const res = await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/posts/ai-draft`, {
            method: "POST",
            body: JSON.stringify({ instruction: instr, publish: false }),
          });
          outTitleEl.value = (res.title || "").trim();
          outContentEl.value = (res.draft || "").trim();
          modelPillEl.textContent = res.model ? `Model: ${res.model}` : "Light model";
          previewEl.classList.remove("hidden");
          regenBtn.classList.remove("hidden");
          regenBtn.disabled = false;
          instructionEl.disabled = false;
          actionBtn.textContent = "Continue";
          actionBtn.disabled = false;
          phase = "ready";
        } catch (err) {
          setError(`AI draft failed: ${err.message}`);
          instructionEl.disabled = false;
          regenBtn.disabled = false;
          actionBtn.textContent = previewEl.classList.contains("hidden") ? "Generate Draft" : "Continue";
          actionBtn.disabled = false;
          phase = previewEl.classList.contains("hidden") ? "idle" : "ready";
        }
      }

      backdrop.querySelectorAll("[data-draft-cancel]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (phase === "loading") return;
          cleanup(null);
        });
      });

      backdrop.addEventListener("click", (e) => {
        if (e.target === backdrop && phase !== "loading") cleanup(null);
      });

      regenBtn.addEventListener("click", () => {
        if (phase === "loading") return;
        runGeneration();
      });

      formEl.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (phase === "loading") return;
        if (phase === "ready") {
          cleanup({
            title: outTitleEl.value.trim(),
            draft: outContentEl.value.trim(),
          });
          return;
        }
        await runGeneration();
      });
    });
  }

  async function openClassroom(classroomId, workspaces = [], { push = true } = {}) {
    activeClassroomId = classroomId;
    if (push && onUrlChange) onUrlChange(`/classroom/${encodeURIComponent(classroomId)}`);
    homeEl.classList.add("hidden");
    detailEl.classList.remove("hidden");

    const [data, linkedRepos] = await Promise.all([
      apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}`),
      apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/repositories`),
    ]);
    if (onClassroomsChanged) onClassroomsChanged();
    const cr = data.classroom;
    const mem = data.membership;
    const isManager = mem.member_role === "owner" || mem.member_role === "moderator";
    const isOwner = mem.member_role === "owner";
    const materialsList = Array.isArray(data.materials) ? data.materials : [];
    const showMaterialsTab = isManager || Boolean(data.has_visible_materials);
    if (activeSubtab === "materials" && !showMaterialsTab) {
      activeSubtab = "channel";
    }

    detailEl.innerHTML = `
      <div class="classroom-detail-header">
        <div>
          <div class="row-actions" style="margin-bottom:8px;">
            <button type="button" id="cr-back-home-btn" class="btn btn-secondary btn-sm">← All Classrooms</button>
            <span class="pill pill-classroom">${esc(mem.member_role)}</span>
            <span class="pill">${cr.is_official ? "Official" : "Personal"}</span>
            ${cr.join_code ? `<span class="pill">Join Code: <strong>${esc(cr.join_code)}</strong></span>` : ""}
          </div>
          <h2 style="margin:0 0 4px;">${esc(cr.name)}</h2>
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
        ${showMaterialsTab ? `<button type="button" class="tab-btn ${activeSubtab === "materials" ? "active" : ""}" data-cr-tab="materials">Course Material (${materialsList.length})</button>` : ""}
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
        if (activeSubtab !== "materials") activeMaterialId = null;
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
            <div class="post-card ${p.pinned ? "pinned" : ""}" data-post-id="${esc(p.id)}" title="Right-click for notice options">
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
          await openClassroom(classroomId, workspaces, { push: false });
        });

        document.getElementById("cr-ai-draft-btn").addEventListener("click", async () => {
          const draftResult = await openAiDraftModal(classroomId);
          if (!draftResult) return;
          const titleBox = document.getElementById("cr-post-title");
          const contentBox = document.getElementById("cr-post-content");
          if (titleBox && draftResult.title) titleBox.value = draftResult.title;
          if (contentBox) contentBox.value = draftResult.draft || "";
          if (contentBox) contentBox.focus();
        });
      }

      const postMap = new Map(data.posts.map((p) => [p.id, p]));
      bodyEl.querySelectorAll("[data-post-id]").forEach((card) => {
        card.addEventListener("contextmenu", (e) => {
          const sel = window.getSelection();
          if (sel && !sel.isCollapsed) return;
          const post = postMap.get(card.dataset.postId);
          if (!post) return;
          const items = [
            {
              label: "Copy Notice Text",
              icon: "📋",
              onClick: () => {
                const full = post.title ? `${post.title}\n\n${post.content}` : post.content;
                navigator.clipboard?.writeText(full).catch(() => {});
              },
            },
          ];
          if (isManager) {
            items.push({ separator: true });
            items.push({
              label: "Delete Post",
              icon: "🗑",
              danger: true,
              onClick: async () => {
                await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/posts/${encodeURIComponent(post.id)}`, {
                  method: "DELETE",
                });
                await openClassroom(classroomId, workspaces, { push: false });
              },
            });
          }
          showContextMenu(e, items);
        });
      });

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
    } else if (activeSubtab === "materials" && showMaterialsTab) {
      await renderCourseMaterialTab(bodyEl, { classroomId, cr, isManager, isOwner, materialsList, workspaces });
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
            <div id="cr-resource-status" class="alert alert-info hidden" style="margin-top:10px;"></div>
          </div>
        ` : `<div id="cr-resource-status" class="alert alert-info hidden" style="margin-bottom:10px;"></div>`}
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
        const uploadBtn = document.getElementById("cr-upload-resource-btn");
        const statusEl = document.getElementById("cr-resource-status");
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
          resInput.value = "";
          resInput.click();
        });
        resInput.addEventListener("change", async () => {
          if (!resInput.files || !resInput.files.length) return;
          const file = resInput.files[0];
          const origText = uploadBtn.textContent;
          uploadBtn.disabled = true;
          uploadBtn.textContent = "Uploading & Indexing...";
          setStatus(`Uploading '${file.name}' and indexing into classroom RAG...`, "info");
          try {
            const fd = new FormData();
            fd.append("file", file);
            fd.append("visibility", document.getElementById("cr-upload-visibility").value);
            await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/attachments`, {
              method: "POST",
              body: fd,
            });
            if (onClassroomsChanged) await onClassroomsChanged();
            await openClassroom(classroomId, workspaces);
          } catch (err) {
            setStatus(`Upload failed: ${err.message}`, "error");
            uploadBtn.disabled = false;
            uploadBtn.textContent = origText;
          }
        });

        bodyEl.querySelectorAll("[data-toggle-vis]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const nextVis = btn.dataset.curVis === "visible" ? "hidden" : "visible";
            const origText = btn.textContent;
            btn.disabled = true;
            btn.textContent = "Updating...";
            setStatus(`Changing resource visibility to ${nextVis}...`, "info");
            try {
              await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/attachments/${encodeURIComponent(btn.dataset.toggleVis)}`, {
                method: "PATCH",
                body: JSON.stringify({ visibility: nextVis }),
              });
              await openClassroom(classroomId, workspaces);
            } catch (err) {
              setStatus(`Visibility update failed: ${err.message}`, "error");
              btn.disabled = false;
              btn.textContent = origText;
            }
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
            const origText = btn.textContent;
            btn.disabled = true;
            btn.textContent = "Deleting...";
            setStatus("Deleting resource and updating RAG index...", "info");
            try {
              await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/attachments/${encodeURIComponent(btn.dataset.delRes)}`, {
                method: "DELETE",
              });
              if (onClassroomsChanged) await onClassroomsChanged();
              await openClassroom(classroomId, workspaces);
            } catch (err) {
              setStatus(`Delete failed: ${err.message}`, "error");
              btn.disabled = false;
              btn.textContent = origText;
            }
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
              <thead><tr><th>Name</th><th>Sensitivity</th><th>Owner</th><th>Action</th></tr></thead>
              <tbody>
                ${linkedRepos.map((r) => `
                  <tr>
                    <td>📦 ${esc(r.name)}</td>
                    <td><span class="pill">${esc(r.sensitivity)}</span></td>
                    <td class="small">${esc(r.owner_name || r.owner_email)}</td>
                    <td>
                      <div class="row-actions">
                        ${r.can_open ? `<a href="/repositories/${encodeURIComponent(r.id)}" class="btn btn-secondary btn-sm">Open Repository</a>` : ""}
                        ${isManager ? `<button type="button" class="btn btn-danger btn-sm" data-unlink-repo="${esc(r.id)}">Unlink</button>` : (!r.can_open ? `<span class="small muted">—</span>` : "")}
                      </div>
                    </td>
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

  async function renderCourseMaterialTab(bodyEl, { classroomId, cr, isManager, materialsList, workspaces }) {
    const typeLabel = (t) => ({
      assignment: "Assignment",
      quiz: "Quiz",
      flashcards: "Flash Cards",
      revision_notes: "Revision Notes",
    }[t] || t);

    if (activeMaterialId) {
      let mat = null;
      try {
        mat = await apiFetch(`/api/materials/${encodeURIComponent(activeMaterialId)}`);
      } catch (err) {
        activeMaterialId = null;
      }
      if (mat) {
        await renderMaterialDetail(bodyEl, mat, { classroomId, isManager, workspaces });
        return;
      }
    }

    const canGenerateHere = materialsList.length >= 0; // actual eligibility enforced by /generate-material
    bodyEl.innerHTML = `
      ${isManager ? `
        <div class="admin-section">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
            <h3 style="margin:0;">Upload Assignment or Revision Notes</h3>
            <a href="/generate-material?classroom=${encodeURIComponent(classroomId)}" class="btn btn-primary btn-sm">✨ Generate Material with AI</a>
          </div>
          <form id="cm-upload-form" class="inline-form" style="align-items:flex-end;">
            <label>Type
              <select id="cm-up-type">
                <option value="assignment">Assignment</option>
                <option value="revision_notes">Revision Notes</option>
              </select>
            </label>
            <label>Title
              <input type="text" id="cm-up-title" placeholder="Optional (defaults to filename)" />
            </label>
            <label id="cm-up-marks-wrap">Max Marks (optional)
              <input type="number" step="any" min="0" id="cm-up-marks" placeholder="e.g. 100" style="width:110px;" />
            </label>
            <label>Visibility
              <select id="cm-up-vis">
                <option value="visible">Visible to Members</option>
                <option value="hidden">Hidden (Manager-Only)</option>
              </select>
            </label>
            <input type="file" id="cm-up-file" class="hidden"
              accept=".pdf,.docx,.txt,.md,.json,.csv,.py,.html,.js,.ts,.c,.cpp,.rs,.go,.yaml,.yml,.png,.jpg,.jpeg,.webp,.bmp,.gif,.tiff" />
            <button type="button" id="cm-up-choose-btn" class="btn btn-secondary btn-sm">📎 Choose File &amp; Upload</button>
          </form>
          <div id="cm-status-banner" class="alert alert-info hidden" style="margin-top:10px;"></div>
        </div>
      ` : `<div id="cm-status-banner" class="alert alert-info hidden" style="margin-bottom:10px;"></div>`}

      <div class="admin-section">
        <h3>Course Material</h3>
        ${materialsList.length === 0 ? `<p class="muted">No course material available yet.</p>` : `
          <table class="data-table">
            <thead>
              <tr>
                <th>Title</th>
                <th>Type</th>
                <th>Origin</th>
                ${isManager ? "<th>Visibility</th><th>Activity</th>" : "<th>Status / Marks</th>"}
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              ${materialsList.map((m) => {
                let statusCell = "—";
                if (isManager) {
                  if (m.material_type === "assignment") {
                    statusCell = `${m.submission_count || 0} submission(s)${m.max_marks != null ? ` · Max ${m.max_marks}` : ""}`;
                  } else if (m.material_type === "quiz") {
                    statusCell = `${m.response_count || 0} response(s) · ${m.results_released ? "Released" : "Unreleased"}`;
                  } else {
                    statusCell = "Study material";
                  }
                } else {
                  if (m.material_type === "assignment") {
                    if (m.my_submission) {
                      const effMax = m.max_marks != null ? m.max_marks : m.my_submission.max_marks_override;
                      statusCell = m.my_submission.score != null
                        ? `Graded: ${m.my_submission.score}${effMax != null ? ` / ${effMax}` : ""}`
                        : `Submitted (${m.my_submission.original_filename})`;
                    } else {
                      statusCell = `Not submitted${m.max_marks != null ? ` · Max ${m.max_marks}` : ""}`;
                    }
                  } else if (m.material_type === "quiz") {
                    if (m.my_attempt) {
                      statusCell = m.my_attempt.results_released
                        ? `Score: ${m.my_attempt.score} / ${m.my_attempt.max_score}`
                        : "Submitted (Pending Release)";
                    } else {
                      statusCell = "Not attempted";
                    }
                  } else {
                    statusCell = "Available";
                  }
                }
                const canDl = m.material_type === "assignment" || m.material_type === "revision_notes";
                return `
                  <tr>
                    <td><strong>${esc(m.title)}</strong></td>
                    <td><span class="pill">${esc(typeLabel(m.material_type))}</span></td>
                    <td class="small muted">${esc(m.source_origin)}</td>
                    ${isManager ? `
                      <td><span class="chip-tag ${m.visibility === "hidden" ? "chip-tag-hidden" : "chip-tag-rag"}">${esc(m.visibility)}</span></td>
                      <td class="small">${esc(statusCell)}</td>
                    ` : `<td class="small">${esc(statusCell)}</td>`}
                    <td>
                      <div class="row-actions">
                        <button type="button" class="btn btn-primary btn-sm" data-open-mat="${esc(m.id)}">Open</button>
                        ${canDl ? `<button type="button" class="btn btn-secondary btn-sm" data-dl-mat="${esc(m.id)}" data-dl-name="${esc(m.title)}">Download</button>` : ""}
                        ${isManager ? `
                          <button type="button" class="btn btn-secondary btn-sm" data-vis-mat="${esc(m.id)}" data-cur-vis="${esc(m.visibility)}">${m.visibility === "visible" ? "Hide" : "Make Visible"}</button>
                          <button type="button" class="btn btn-danger btn-sm" data-del-mat="${esc(m.id)}">Delete</button>
                        ` : ""}
                      </div>
                    </td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        `}
      </div>
    `;

    const statusEl = document.getElementById("cm-status-banner");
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

    if (isManager) {
      const typeSel = document.getElementById("cm-up-type");
      const marksWrap = document.getElementById("cm-up-marks-wrap");
      typeSel.addEventListener("change", () => {
        marksWrap.style.display = typeSel.value === "assignment" ? "" : "none";
      });

      const fileInput = document.getElementById("cm-up-file");
      const chooseBtn = document.getElementById("cm-up-choose-btn");
      chooseBtn.addEventListener("click", () => {
        fileInput.value = "";
        fileInput.click();
      });
      fileInput.addEventListener("change", async () => {
        if (!fileInput.files || !fileInput.files.length) return;
        const file = fileInput.files[0];
        const origText = chooseBtn.textContent;
        chooseBtn.disabled = true;
        chooseBtn.textContent = "Uploading & Indexing...";
        setStatus(`Uploading '${file.name}'...`, "info");
        try {
          const fd = new FormData();
          fd.append("material_type", typeSel.value);
          fd.append("title", document.getElementById("cm-up-title").value.trim());
          fd.append("visibility", document.getElementById("cm-up-vis").value);
          const mVal = document.getElementById("cm-up-marks").value.trim();
          if (typeSel.value === "assignment" && mVal !== "") {
            fd.append("max_marks", mVal);
          }
          fd.append("file", file);
          await apiFetch(`/api/classrooms/${encodeURIComponent(classroomId)}/materials/upload`, {
            method: "POST",
            body: fd,
          });
          await openClassroom(classroomId, workspaces);
        } catch (err) {
          setStatus(`Upload failed: ${err.message}`, "error");
          chooseBtn.disabled = false;
          chooseBtn.textContent = origText;
        }
      });

      bodyEl.querySelectorAll("[data-vis-mat]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const nextVis = btn.dataset.curVis === "visible" ? "hidden" : "visible";
          const origText = btn.textContent;
          btn.disabled = true;
          btn.textContent = "Updating...";
          setStatus(`Updating material visibility to ${nextVis}...`, "info");
          try {
            await apiFetch(`/api/materials/${encodeURIComponent(btn.dataset.visMat)}`, {
              method: "PATCH",
              body: JSON.stringify({ visibility: nextVis }),
            });
            await openClassroom(classroomId, workspaces);
          } catch (err) {
            setStatus(`Update failed: ${err.message}`, "error");
            btn.disabled = false;
            btn.textContent = origText;
          }
        });
      });

      bodyEl.querySelectorAll("[data-del-mat]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const ok = await showConfirmModal({
            title: "Delete Course Material",
            message: "Delete this course material and all associated submissions/attempts?",
            confirmLabel: "Delete",
            danger: true,
          });
          if (!ok) return;
          const origText = btn.textContent;
          btn.disabled = true;
          btn.textContent = "Deleting...";
          setStatus("Deleting material...", "info");
          try {
            await apiFetch(`/api/materials/${encodeURIComponent(btn.dataset.delMat)}`, {
              method: "DELETE",
            });
            await openClassroom(classroomId, workspaces);
          } catch (err) {
            setStatus(`Delete failed: ${err.message}`, "error");
            btn.disabled = false;
            btn.textContent = origText;
          }
        });
      });
    }

    bodyEl.querySelectorAll("[data-open-mat]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeMaterialId = btn.dataset.openMat;
        openClassroom(classroomId, workspaces, { push: false });
      });
    });

    bodyEl.querySelectorAll("[data-dl-mat]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const origText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "Downloading...";
        try {
          await downloadAuthFile(
            `/api/materials/${encodeURIComponent(btn.dataset.dlMat)}/download`,
            `${btn.dataset.dlName || "material"}.pdf`
          );
        } catch (err) {
          setStatus(err.message, "error");
        } finally {
          btn.disabled = false;
          btn.textContent = origText;
        }
      });
    });
  }

  async function renderMaterialDetail(bodyEl, mat, { classroomId, isManager, workspaces }) {
    const canDl = mat.material_type === "assignment" || mat.material_type === "revision_notes";
    const typeLabel = ({
      assignment: "Assignment",
      quiz: "Quiz",
      flashcards: "Flash Cards",
      revision_notes: "Revision Notes",
    }[mat.material_type] || mat.material_type);

    bodyEl.innerHTML = `
      <div class="admin-section">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;">
          <div>
            <div class="row-actions" style="margin-bottom:8px;">
              <button type="button" id="mat-back-list-btn" class="btn btn-secondary btn-sm">← Back to Course Material</button>
              <span class="pill">${esc(typeLabel)}</span>
              <span class="pill">${esc(mat.source_origin)}</span>
              ${isManager ? `<span class="chip-tag ${mat.visibility === "hidden" ? "chip-tag-hidden" : "chip-tag-rag"}">${esc(mat.visibility)}</span>` : ""}
              ${mat.max_marks != null ? `<span class="pill">Max Marks: ${esc(mat.max_marks)}</span>` : ""}
            </div>
            <h3 style="margin:0;">${esc(mat.title)}</h3>
          </div>
          <div class="row-actions">
            ${canDl ? `<button type="button" id="mat-detail-dl-btn" class="btn btn-secondary btn-sm">⬇ Download${mat.source_origin === "generated" ? " (PDF)" : ""}</button>` : ""}
            ${isManager ? `
              <button type="button" id="mat-detail-vis-btn" class="btn btn-secondary btn-sm">
                ${mat.visibility === "visible" ? "Hide from Members" : "Make Visible"}
              </button>
            ` : ""}
          </div>
        </div>
        <div id="mat-detail-status" class="alert alert-info hidden" style="margin-top:10px;"></div>
      </div>
      <div id="mat-detail-body"></div>
    `;

    const statusEl = document.getElementById("mat-detail-status");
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

    document.getElementById("mat-back-list-btn").addEventListener("click", () => {
      activeMaterialId = null;
      openClassroom(classroomId, workspaces, { push: false });
    });

    const dlBtn = document.getElementById("mat-detail-dl-btn");
    if (dlBtn) {
      dlBtn.addEventListener("click", async () => {
        const orig = dlBtn.textContent;
        dlBtn.disabled = true;
        dlBtn.textContent = "Downloading...";
        try {
          await downloadAuthFile(`/api/materials/${encodeURIComponent(mat.id)}/download`, `${mat.title}.pdf`);
        } catch (err) {
          setStatus(err.message, "error");
        } finally {
          dlBtn.disabled = false;
          dlBtn.textContent = orig;
        }
      });
    }

    const visBtn = document.getElementById("mat-detail-vis-btn");
    if (visBtn) {
      visBtn.addEventListener("click", async () => {
        const nextVis = mat.visibility === "visible" ? "hidden" : "visible";
        visBtn.disabled = true;
        visBtn.textContent = "Updating...";
        try {
          await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ visibility: nextVis }),
          });
          await openClassroom(classroomId, workspaces, { push: false });
        } catch (err) {
          setStatus(err.message, "error");
          visBtn.disabled = false;
        }
      });
    }

    const detailBody = document.getElementById("mat-detail-body");

    if (mat.material_type === "assignment") {
      const mdHtml = mat.source_origin === "generated"
        ? `<div class="md-rendered">${renderMarkdownSafe(mat.markdown_content || "")}</div>`
        : `<p class="small muted">Uploaded file: <strong>${esc(mat.original_filename || mat.title)}</strong></p>`;

      if (isManager) {
        const subs = Array.isArray(mat.submissions) ? mat.submissions : [];
        detailBody.innerHTML = `
          <div class="admin-section">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
              <h4 style="margin:0;">Assignment Details</h4>
              <form id="mat-max-marks-form" class="inline-form" style="margin:0;">
                <label class="small">Max Marks:
                  <input type="number" step="any" min="0" id="mat-max-marks-input" value="${mat.max_marks != null ? esc(mat.max_marks) : ""}" placeholder="Unset" style="width:100px;" />
                </label>
                <button type="submit" class="btn btn-secondary btn-sm">Update Max Marks</button>
              </form>
            </div>
            ${mdHtml}
            ${mat.source_origin === "generated" ? `
              <details style="margin-top:12px;">
                <summary class="small" style="cursor:pointer;">✎ Edit Assignment Markdown</summary>
                <textarea id="mat-edit-md" rows="10" style="width:100%;margin-top:8px;">${esc(mat.markdown_content || "")}</textarea>
                <div class="row-actions" style="margin-top:8px;">
                  <button type="button" id="mat-save-md-btn" class="btn btn-primary btn-sm">Save Changes</button>
                </div>
              </details>
            ` : ""}
          </div>
          <div class="admin-section">
            <h4>Student Submissions (${subs.length})</h4>
            ${subs.length === 0 ? `<p class="muted small">No student submissions yet.</p>` : `
              <table class="data-table">
                <thead>
                  <tr>
                    <th>Student</th>
                    <th>File</th>
                    <th>Score</th>
                    ${mat.max_marks == null ? "<th>Max Marks</th>" : ""}
                    <th>Feedback</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  ${subs.map((s) => `
                    <tr data-sub-row="${esc(s.id)}">
                      <td><div>${esc(s.student_name)}</div><div class="small muted">${esc(s.student_email)}</div></td>
                      <td>
                        <div>${esc(s.original_filename)}</div>
                        <div class="small muted">${esc(formatBytes(s.size_bytes))}</div>
                      </td>
                      <td><input type="number" step="any" min="0" class="compact-input" data-sub-score="${esc(s.id)}" value="${s.score != null ? esc(s.score) : ""}" placeholder="Score" style="width:85px;" /></td>
                      ${mat.max_marks == null ? `<td><input type="number" step="any" min="0" class="compact-input" data-sub-max="${esc(s.id)}" value="${s.max_marks_override != null ? esc(s.max_marks_override) : ""}" placeholder="Max" style="width:85px;" /></td>` : ""}
                      <td><input type="text" class="compact-input" data-sub-fb="${esc(s.id)}" value="${esc(s.feedback || "")}" placeholder="Optional feedback" /></td>
                      <td>
                        <div class="row-actions">
                          <button type="button" class="btn btn-secondary btn-sm" data-dl-sub="${esc(s.id)}" data-dl-sub-name="${esc(s.original_filename)}">Download</button>
                          <button type="button" class="btn btn-primary btn-sm" data-grade-sub="${esc(s.id)}">Save Grade</button>
                        </div>
                      </td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            `}
          </div>
        `;
        bindCodeCopyButtons(detailBody);

        document.getElementById("mat-max-marks-form").addEventListener("submit", async (e) => {
          e.preventDefault();
          const val = document.getElementById("mat-max-marks-input").value.trim();
          await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}`, {
            method: "PATCH",
            body: JSON.stringify(val === "" ? { clear_max_marks: true } : { max_marks: Number(val) }),
          });
          await openClassroom(classroomId, workspaces, { push: false });
        });

        document.getElementById("mat-save-md-btn")?.addEventListener("click", async (e) => {
          const btn = e.currentTarget;
          btn.disabled = true;
          btn.textContent = "Saving...";
          try {
            await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}`, {
              method: "PATCH",
              body: JSON.stringify({ markdown_content: document.getElementById("mat-edit-md").value }),
            });
            await openClassroom(classroomId, workspaces, { push: false });
          } catch (err) {
            setStatus(err.message, "error");
            btn.disabled = false;
            btn.textContent = "Save Changes";
          }
        });

        detailBody.querySelectorAll("[data-dl-sub]").forEach((btn) => {
          btn.addEventListener("click", () => {
            downloadAuthFile(
              `/api/materials/${encodeURIComponent(mat.id)}/submissions/${encodeURIComponent(btn.dataset.dlSub)}/download`,
              btn.dataset.dlSubName || "submission"
            ).catch((err) => setStatus(err.message, "error"));
          });
        });

        detailBody.querySelectorAll("[data-grade-sub]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const sid = btn.dataset.gradeSub;
            const scoreRaw = detailBody.querySelector(`[data-sub-score="${sid}"]`)?.value.trim();
            if (scoreRaw === "") {
              setStatus("Enter a numeric score before saving.", "error");
              return;
            }
            const maxEl = detailBody.querySelector(`[data-sub-max="${sid}"]`);
            const fbEl = detailBody.querySelector(`[data-sub-fb="${sid}"]`);
            const orig = btn.textContent;
            btn.disabled = true;
            btn.textContent = "Saving...";
            try {
              await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}/submissions/${encodeURIComponent(sid)}/grade`, {
                method: "PATCH",
                body: JSON.stringify({
                  score: Number(scoreRaw),
                  max_marks_override: maxEl && maxEl.value.trim() !== "" ? Number(maxEl.value.trim()) : null,
                  feedback: fbEl ? fbEl.value : "",
                }),
              });
              setStatus("Grade saved.", "success");
            } catch (err) {
              setStatus(err.message, "error");
            } finally {
              btn.disabled = false;
              btn.textContent = orig;
            }
          });
        });
      } else {
        const sub = mat.my_submission;
        const effMax = mat.max_marks != null ? mat.max_marks : sub?.max_marks_override;
        detailBody.innerHTML = `
          <div class="admin-section">
            ${mdHtml}
          </div>
          <div class="admin-section">
            <h4>Your Submission</h4>
            ${sub ? `
              <p class="small">Submitted file: <strong>${esc(sub.original_filename)}</strong> (${esc(formatBytes(sub.size_bytes))})</p>
              ${sub.score != null
                ? `<div class="alert alert-success"><strong>Grade:</strong> ${esc(sub.score)}${effMax != null ? ` / ${esc(effMax)}` : ""}${sub.feedback ? `<div class="small" style="margin-top:4px;">Feedback: ${esc(sub.feedback)}</div>` : ""}</div>`
                : `<p class="small muted">Not graded yet.</p>`}
            ` : `<p class="small muted">You have not uploaded a submission yet.</p>`}
            <input type="file" id="student-sub-input" class="hidden" />
            <button type="button" id="student-sub-btn" class="btn btn-primary btn-sm">${sub ? "Replace Submission File" : "Upload Submission"}</button>
          </div>
        `;
        bindCodeCopyButtons(detailBody);

        const subInput = document.getElementById("student-sub-input");
        const subBtn = document.getElementById("student-sub-btn");
        subBtn.addEventListener("click", () => {
          subInput.value = "";
          subInput.click();
        });
        subInput.addEventListener("change", async () => {
          if (!subInput.files || !subInput.files.length) return;
          const orig = subBtn.textContent;
          subBtn.disabled = true;
          subBtn.textContent = "Uploading...";
          setStatus(`Uploading '${subInput.files[0].name}'...`, "info");
          try {
            const fd = new FormData();
            fd.append("file", subInput.files[0]);
            await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}/submissions`, {
              method: "POST",
              body: fd,
            });
            await openClassroom(classroomId, workspaces, { push: false });
          } catch (err) {
            setStatus(`Submission failed: ${err.message}`, "error");
            subBtn.disabled = false;
            subBtn.textContent = orig;
          }
        });
      }
      return;
    }

    if (mat.material_type === "revision_notes") {
      const mdHtml = mat.source_origin === "generated"
        ? `<div class="md-rendered">${renderMarkdownSafe(mat.markdown_content || "")}</div>`
        : `<p class="small muted">Uploaded revision notes: <strong>${esc(mat.original_filename || mat.title)}</strong>. Use the Download button above to save a copy.</p>`;
      detailBody.innerHTML = `
        <div class="admin-section">
          ${mdHtml}
          ${isManager && mat.source_origin === "generated" ? `
            <details style="margin-top:12px;">
              <summary class="small" style="cursor:pointer;">✎ Edit Revision Notes Markdown</summary>
              <textarea id="mat-edit-notes-md" rows="12" style="width:100%;margin-top:8px;">${esc(mat.markdown_content || "")}</textarea>
              <div class="row-actions" style="margin-top:8px;">
                <button type="button" id="mat-save-notes-btn" class="btn btn-primary btn-sm">Save Changes</button>
              </div>
            </details>
          ` : ""}
        </div>
      `;
      bindCodeCopyButtons(detailBody);
      document.getElementById("mat-save-notes-btn")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        btn.textContent = "Saving...";
        try {
          await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ markdown_content: document.getElementById("mat-edit-notes-md").value }),
          });
          await openClassroom(classroomId, workspaces, { push: false });
        } catch (err) {
          setStatus(err.message, "error");
          btn.disabled = false;
          btn.textContent = "Save Changes";
        }
      });
      return;
    }

    if (mat.material_type === "flashcards") {
      const cards = (mat.content && Array.isArray(mat.content.cards)) ? mat.content.cards : [];
      if (isManager) {
        let draftCards = cards.map((c) => ({ ...c }));
        const renderMgrCards = () => {
          detailBody.innerHTML = `
            <div class="admin-section">
              <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
                <h4 style="margin:0;">Editable Flash Cards (${draftCards.length})</h4>
                <div class="row-actions">
                  <button type="button" id="fc-add-card-btn" class="btn btn-secondary btn-sm">+ Add Card</button>
                  <button type="button" id="fc-save-cards-btn" class="btn btn-primary btn-sm">Save Flash Cards</button>
                </div>
              </div>
              <div class="stack-form">
                ${draftCards.map((c, idx) => `
                  <div class="quiz-question-card" data-fc-idx="${idx}">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                      <strong class="small">Card ${idx + 1}</strong>
                      <button type="button" class="btn btn-danger btn-sm" data-fc-del="${idx}">Remove</button>
                    </div>
                    <label><span>Question</span><input type="text" data-fc-q="${idx}" value="${esc(c.question || "")}" /></label>
                    <label><span>Solution</span><input type="text" data-fc-s="${idx}" value="${esc(c.solution || "")}" /></label>
                    <label><span>Explanation</span><textarea rows="2" data-fc-e="${idx}">${esc(c.explanation || "")}</textarea></label>
                  </div>
                `).join("")}
              </div>
            </div>
          `;

          const syncInputs = () => {
            draftCards = draftCards.map((c, idx) => ({
              id: c.id || `c${idx + 1}`,
              question: detailBody.querySelector(`[data-fc-q="${idx}"]`)?.value || "",
              solution: detailBody.querySelector(`[data-fc-s="${idx}"]`)?.value || "",
              explanation: detailBody.querySelector(`[data-fc-e="${idx}"]`)?.value || "",
            }));
          };

          detailBody.querySelectorAll("[data-fc-del]").forEach((btn) => {
            btn.addEventListener("click", () => {
              syncInputs();
              draftCards.splice(Number(btn.dataset.fcDel), 1);
              renderMgrCards();
            });
          });
          document.getElementById("fc-add-card-btn").addEventListener("click", () => {
            syncInputs();
            draftCards.push({ id: `c${draftCards.length + 1}`, question: "", solution: "", explanation: "" });
            renderMgrCards();
          });
          document.getElementById("fc-save-cards-btn").addEventListener("click", async (e) => {
            syncInputs();
            const btn = e.currentTarget;
            btn.disabled = true;
            btn.textContent = "Saving...";
            try {
              await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}`, {
                method: "PATCH",
                body: JSON.stringify({ content_json: { title: mat.title, cards: draftCards } }),
              });
              setStatus("Flash cards saved.", "success");
            } catch (err) {
              setStatus(err.message, "error");
            } finally {
              btn.disabled = false;
              btn.textContent = "Save Flash Cards";
            }
          });
        };
        renderMgrCards();
      } else {
        detailBody.innerHTML = `
          <div class="flashcard-grid">
            ${cards.map((c, idx) => `
              <div class="flashcard-tile" data-fc-tile="${idx}">
                <div class="flashcard-front">
                  <div class="small muted">Card ${idx + 1}</div>
                  <div class="flashcard-question">${esc(c.question)}</div>
                  <button type="button" class="btn btn-secondary btn-sm flashcard-toggle-btn" data-fc-toggle="${idx}" aria-expanded="false">Unhide</button>
                </div>
                <div class="flashcard-answer-panel" id="fc-ans-${idx}">
                  <div class="flashcard-solution"><strong>Solution:</strong> ${esc(c.solution)}</div>
                  ${c.explanation ? `<div class="flashcard-explanation small muted"><strong>Explanation:</strong> ${esc(c.explanation)}</div>` : ""}
                </div>
              </div>
            `).join("")}
          </div>
        `;
        detailBody.querySelectorAll("[data-fc-toggle]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const idx = btn.dataset.fcToggle;
            const panel = document.getElementById(`fc-ans-${idx}`);
            if (!panel) return;
            const revealed = panel.classList.toggle("is-revealed");
            btn.textContent = revealed ? "Hide" : "Unhide";
            btn.setAttribute("aria-expanded", revealed ? "true" : "false");
          });
        });
      }
      return;
    }

    if (mat.material_type === "quiz") {
      const questions = (mat.content && Array.isArray(mat.content.questions)) ? mat.content.questions : [];
      if (isManager) {
        const attempts = Array.isArray(mat.attempts) ? mat.attempts : [];
        let draftQuiz = JSON.parse(JSON.stringify(mat.content || { title: mat.title, questions: [], answer_key_notes: "" }));

        const renderQuizMgr = () => {
          detailBody.innerHTML = `
            <div class="admin-section">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
                <div>
                  <h4 style="margin:0;">Quiz Responses &amp; Release (${attempts.length} response${attempts.length === 1 ? "" : "s"})</h4>
                  <div class="small muted">${mat.results_released ? "Results are currently RELEASED to students." : "Results are currently HIDDEN from students."}</div>
                </div>
                <button type="button" id="quiz-release-btn" class="btn ${mat.results_released ? "btn-secondary" : "btn-primary"} btn-sm">
                  ${mat.results_released ? "Hide Results" : "Release Results"}
                </button>
              </div>
              ${attempts.length === 0 ? `<p class="muted small" style="margin-top:10px;">No student responses yet.</p>` : `
                <table class="data-table" style="margin-top:10px;">
                  <thead><tr><th>Student</th><th>Auto Score</th><th>Override Score</th><th>Action</th></tr></thead>
                  <tbody>
                    ${attempts.map((a) => `
                      <tr>
                        <td><div>${esc(a.student_name)}</div><div class="small muted">${esc(a.student_email)}</div></td>
                        <td>${esc(a.auto_score)} / ${esc(a.max_score)}</td>
                        <td><input type="number" step="any" min="0" data-qa-ov="${esc(a.id)}" value="${a.override_score != null ? esc(a.override_score) : ""}" placeholder="${esc(a.auto_score)}" style="width:95px;" /></td>
                        <td><button type="button" class="btn btn-primary btn-sm" data-qa-save="${esc(a.id)}">Save Score</button></td>
                      </tr>
                    `).join("")}
                  </tbody>
                </table>
              `}
            </div>

            <div class="admin-section">
              <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
                <h4 style="margin:0;">Quiz Questions &amp; Answer Key (${(draftQuiz.questions || []).length} questions)</h4>
                <div class="row-actions">
                  <button type="button" id="qz-add-q-btn" class="btn btn-secondary btn-sm">+ Add Question</button>
                  <button type="button" id="qz-save-btn" class="btn btn-primary btn-sm">Save Quiz &amp; Key</button>
                </div>
              </div>
              <div class="stack-form">
                ${(draftQuiz.questions || []).map((q, qIdx) => `
                  <div class="quiz-question-card">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                      <strong class="small">Question ${qIdx + 1}</strong>
                      <button type="button" class="btn btn-danger btn-sm" data-qz-del-q="${qIdx}">Remove</button>
                    </div>
                    <label><span>Prompt</span><textarea rows="2" data-qz-q="${qIdx}">${esc(q.question || "")}</textarea></label>
                    <div class="small" style="margin:6px 0 4px;">Options (select correct answer):</div>
                    ${(q.options || []).map((opt, oIdx) => `
                      <div class="row-actions" style="margin-bottom:4px;align-items:center;">
                        <input type="radio" name="qz-corr-${qIdx}" value="${oIdx}" ${Number(q.correct_index) === oIdx ? "checked" : ""} />
                        <input type="text" data-qz-opt="${qIdx}:${oIdx}" value="${esc(opt)}" style="flex:1;" />
                        <button type="button" class="icon-btn" data-qz-del-opt="${qIdx}:${oIdx}" title="Remove option">✕</button>
                      </div>
                    `).join("")}
                    <button type="button" class="btn btn-secondary btn-sm" data-qz-add-opt="${qIdx}" style="margin-top:4px;">+ Add Choice</button>
                    <label style="margin-top:6px;"><span>Explanation</span><input type="text" data-qz-exp="${qIdx}" value="${esc(q.explanation || "")}" /></label>
                  </div>
                `).join("")}
                <label><span>Answer Key Notes</span>
                  <textarea rows="2" id="qz-key-notes">${esc(draftQuiz.answer_key_notes || "")}</textarea>
                </label>
              </div>
            </div>
          `;

          const syncQuiz = () => {
            draftQuiz.questions = (draftQuiz.questions || []).map((q, qIdx) => {
              const opts = (q.options || []).map((_, oIdx) => detailBody.querySelector(`[data-qz-opt="${qIdx}:${oIdx}"]`)?.value || "");
              const checked = detailBody.querySelector(`input[name="qz-corr-${qIdx}"]:checked`);
              return {
                id: q.id || `q${qIdx + 1}`,
                question: detailBody.querySelector(`[data-qz-q="${qIdx}"]`)?.value || "",
                options: opts,
                correct_index: checked ? Number(checked.value) : 0,
                explanation: detailBody.querySelector(`[data-qz-exp="${qIdx}"]`)?.value || "",
              };
            });
            const notesEl = document.getElementById("qz-key-notes");
            if (notesEl) draftQuiz.answer_key_notes = notesEl.value;
          };

          document.getElementById("quiz-release-btn").addEventListener("click", async (e) => {
            const btn = e.currentTarget;
            btn.disabled = true;
            await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}/quiz/release`, {
              method: "PATCH",
              body: JSON.stringify({ results_released: !mat.results_released }),
            });
            await openClassroom(classroomId, workspaces, { push: false });
          });

          detailBody.querySelectorAll("[data-qa-save]").forEach((btn) => {
            btn.addEventListener("click", async () => {
              const aid = btn.dataset.qaSave;
              const raw = detailBody.querySelector(`[data-qa-ov="${aid}"]`)?.value.trim();
              btn.disabled = true;
              btn.textContent = "Saving...";
              try {
                await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}/quiz/attempts/${encodeURIComponent(aid)}/grade`, {
                  method: "PATCH",
                  body: JSON.stringify({ override_score: raw === "" ? null : Number(raw) }),
                });
                setStatus("Quiz marking updated.", "success");
              } catch (err) {
                setStatus(err.message, "error");
              } finally {
                btn.disabled = false;
                btn.textContent = "Save Score";
              }
            });
          });

          detailBody.querySelectorAll("[data-qz-del-q]").forEach((btn) => {
            btn.addEventListener("click", () => {
              syncQuiz();
              draftQuiz.questions.splice(Number(btn.dataset.qzDelQ), 1);
              renderQuizMgr();
            });
          });
          detailBody.querySelectorAll("[data-qz-add-opt]").forEach((btn) => {
            btn.addEventListener("click", () => {
              syncQuiz();
              const qi = Number(btn.dataset.qzAddOpt);
              draftQuiz.questions[qi].options.push(`Option ${draftQuiz.questions[qi].options.length + 1}`);
              renderQuizMgr();
            });
          });
          detailBody.querySelectorAll("[data-qz-del-opt]").forEach((btn) => {
            btn.addEventListener("click", () => {
              syncQuiz();
              const [qi, oi] = btn.dataset.qzDelOpt.split(":").map(Number);
              if (draftQuiz.questions[qi].options.length <= 2) {
                setStatus("Each question must have at least 2 choices.", "error");
                return;
              }
              draftQuiz.questions[qi].options.splice(oi, 1);
              if (draftQuiz.questions[qi].correct_index >= draftQuiz.questions[qi].options.length) {
                draftQuiz.questions[qi].correct_index = 0;
              }
              renderQuizMgr();
            });
          });
          document.getElementById("qz-add-q-btn").addEventListener("click", () => {
            syncQuiz();
            draftQuiz.questions.push({
              id: `q${draftQuiz.questions.length + 1}`,
              question: "New question",
              options: ["Option A", "Option B", "Option C", "Option D"],
              correct_index: 0,
              explanation: "",
            });
            renderQuizMgr();
          });
          document.getElementById("qz-save-btn").addEventListener("click", async (e) => {
            syncQuiz();
            const btn = e.currentTarget;
            btn.disabled = true;
            btn.textContent = "Saving...";
            try {
              await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}`, {
                method: "PATCH",
                body: JSON.stringify({ content_json: draftQuiz }),
              });
              setStatus("Quiz & answer key saved.", "success");
            } catch (err) {
              setStatus(err.message, "error");
            } finally {
              btn.disabled = false;
              btn.textContent = "Save Quiz & Key";
            }
          });
        };
        renderQuizMgr();
      } else {
        const attempt = mat.my_attempt;
        if (attempt) {
          const released = Boolean(attempt.results_released);
          detailBody.innerHTML = `
            <div class="admin-section">
              ${released
                ? `<div class="alert alert-success"><strong>Quiz Results Released:</strong> Score <strong>${esc(attempt.score)} / ${esc(attempt.max_score)}</strong></div>`
                : `<div class="alert alert-info">You have submitted this quiz. Results and correct answers will appear here once released by the instructor.</div>`}
              <div class="stack-form" style="margin-top:12px;">
                ${questions.map((q, qIdx) => {
                  const qid = q.id || `q${qIdx + 1}`;
                  const chosen = attempt.answers ? attempt.answers[qid] : undefined;
                  const corr = released ? Number(q.correct_index) : -1;
                  return `
                    <div class="quiz-question-card">
                      <div><strong>${qIdx + 1}. ${esc(q.question)}</strong></div>
                      <ul style="margin:8px 0 4px;padding-left:18px;list-style:none;">
                        ${(q.options || []).map((opt, oIdx) => {
                          const isChosen = Number(chosen) === oIdx;
                          const isCorrect = released && oIdx === corr;
                          const badge = isCorrect ? ` <span class="pill pill-ok">Correct</span>` : (released && isChosen && !isCorrect ? ` <span class="pill pill-warn">Your Answer</span>` : (isChosen ? ` <span class="pill">Selected</span>` : ""));
                          return `<li style="margin:4px 0;">${String.fromCharCode(97 + oIdx)}. ${esc(opt)}${badge}</li>`;
                        }).join("")}
                      </ul>
                      ${released && q.explanation ? `<div class="small muted" style="margin-top:6px;"><strong>Explanation:</strong> ${esc(q.explanation)}</div>` : ""}
                    </div>
                  `;
                }).join("")}
              </div>
            </div>
          `;
        } else {
          detailBody.innerHTML = `
            <form id="student-quiz-form" class="admin-section stack-form">
              <p class="small muted" style="margin:0;">Select one option per question. You have a single attempt for this quiz.</p>
              ${questions.map((q, qIdx) => {
                const qid = q.id || `q${qIdx + 1}`;
                return `
                  <div class="quiz-question-card">
                    <div style="margin-bottom:6px;"><strong>${qIdx + 1}. ${esc(q.question)}</strong></div>
                    ${(q.options || []).map((opt, oIdx) => `
                      <label style="flex-direction:row;align-items:center;gap:8px;margin:4px 0;font-weight:400;">
                        <input type="radio" name="sq-${esc(qid)}" value="${oIdx}" required />
                        <span>${String.fromCharCode(97 + oIdx)}. ${esc(opt)}</span>
                      </label>
                    `).join("")}
                  </div>
                `;
              }).join("")}
              <div>
                <button type="submit" id="student-quiz-submit-btn" class="btn btn-primary">Submit Quiz</button>
              </div>
            </form>
          `;
          document.getElementById("student-quiz-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            const answers = {};
            questions.forEach((q, qIdx) => {
              const qid = q.id || `q${qIdx + 1}`;
              const checked = detailBody.querySelector(`input[name="sq-${qid}"]:checked`);
              if (checked) answers[qid] = Number(checked.value);
            });
            const btn = document.getElementById("student-quiz-submit-btn");
            btn.disabled = true;
            btn.textContent = "Submitting...";
            try {
              await apiFetch(`/api/materials/${encodeURIComponent(mat.id)}/quiz/submit`, {
                method: "POST",
                body: JSON.stringify({ answers }),
              });
              await openClassroom(classroomId, workspaces, { push: false });
            } catch (err) {
              setStatus(err.message, "error");
              btn.disabled = false;
              btn.textContent = "Submit Quiz";
            }
          });
        }
      }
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
