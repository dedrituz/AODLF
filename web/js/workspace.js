import { apiFetch } from "./api.js";
import { esc, showConfirmModal, showFormModal } from "./shell.js";

export function initWorkspaceModule({
  onSelectChat,
  onSelectClassroom,
  onCreateClassroomClick,
  onWorkspacesUpdated,
}) {
  const treeEl = document.getElementById("workspace-tree");
  const newClassroomBtn = document.getElementById("new-classroom-btn");
  const newChatBtn = document.getElementById("new-chat-btn");
  const newWsBtn = document.getElementById("new-workspace-btn");
  const sidebarHintEl = document.getElementById("sidebar-mode-hint");

  let workspaces = [];
  let chats = [];
  let classrooms = [];
  let currentMode = "classroom";
  let activeChatId = null;
  let activeClassroomId = null;

  function getModeChats() {
    return chats
      .filter((c) => (c.mode || "exploration") === currentMode)
      .sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
  }

  function updateModeControls() {
    if (currentMode === "classroom") {
      if (newClassroomBtn) newClassroomBtn.classList.remove("hidden");
      if (newChatBtn) newChatBtn.textContent = "+ Chat";
      if (sidebarHintEl) {
        sidebarHintEl.textContent = "Workspaces sort your sidebar only; chats stay context-isolated.";
      }
    } else {
      if (newClassroomBtn) newClassroomBtn.classList.add("hidden");
      if (newChatBtn) newChatBtn.textContent = "+ New Research Chat";
      if (sidebarHintEl) {
        sidebarHintEl.textContent = "Research chats stay isolated and open-domain in Research Mode.";
      }
    }
  }

  function setMode(mode) {
    currentMode = mode === "classroom" ? "classroom" : "exploration";
    updateModeControls();
    render();
  }

  async function refresh() {
    const reqs = [apiFetch("/api/workspaces"), apiFetch("/api/chats")];
    if (currentMode === "classroom") reqs.push(apiFetch("/api/classrooms"));
    const results = await Promise.all(reqs);
    workspaces = results[0];
    chats = results[1];
    if (currentMode === "classroom") classrooms = results[2] || [];
    if (onWorkspacesUpdated) onWorkspacesUpdated(workspaces);
    render();
    return { workspaces, chats, classrooms };
  }

  function setActiveSelection({ chatId = null, classroomId = null } = {}) {
    activeChatId = chatId;
    activeClassroomId = classroomId;
    render();
  }

  function renderChatRow(c, extraClass = "") {
    const isActive = c.id === activeChatId;
    const isClassroom = c.mode === "classroom";
    const modeTag = isClassroom ? "C" : "R";
    const pillClass = isClassroom ? "pill pill-classroom" : "pill pill-research";
    return `
      <div class="chat-item ${extraClass} ${isActive ? "active" : ""}" data-chat-id="${esc(c.id)}">
        <span class="${pillClass}" title="${isClassroom ? "Classroom" : "Research"}">${modeTag}</span>
        <span class="chat-item-title" title="${esc(c.title)}">${esc(c.title)}</span>
        <button type="button" class="icon-btn" data-del-chat="${esc(c.id)}" title="Delete chat">✕</button>
      </div>
    `;
  }

  function renderClassroomBlock(cr, crChats, extraClass = "") {
    const isActive = cr.id === activeClassroomId && !activeChatId;
    return `
      <div class="classroom-block ${extraClass}">
        <div class="classroom-row ${isActive ? "active" : ""}" data-open-cr="${esc(cr.id)}">
          <span class="chat-item-title" title="${esc(cr.name)}">🏫 ${esc(cr.name)}</span>
          <span>
            <button type="button" class="icon-btn" data-add-cr-chat="${esc(cr.id)}" title="New chat in classroom">+</button>
          </span>
        </div>
        ${crChats.length ? `
          <div class="classroom-nested-chats">
            ${crChats.map((c) => renderChatRow(c)).join("")}
          </div>
        ` : ""}
      </div>
    `;
  }

  function render() {
    updateModeControls();
    const modeChats = getModeChats();
    const recent7 = modeChats.slice(0, 7);

    let html = "";

    // 1. Recent Conversations (Top 7)
    html += `<div class="sidebar-section">`;
    html += `<div class="sidebar-section-title"><span>Recent Conversations</span><span class="small">${recent7.length}/7</span></div>`;
    if (recent7.length === 0) {
      html += `<div class="muted small" style="padding:4px 2px;">No recent conversations</div>`;
    } else {
      html += `<div class="unassigned-list">${recent7.map((c) => renderChatRow(c, "unassigned-item")).join("")}</div>`;
    }
    html += `</div>`;

    // 2. Classrooms Category (Classroom mode only)
    if (currentMode === "classroom") {
      const chatsByClassroom = new Map();
      modeChats.forEach((c) => {
        if (c.classroom_id) {
          if (!chatsByClassroom.has(c.classroom_id)) chatsByClassroom.set(c.classroom_id, []);
          chatsByClassroom.get(c.classroom_id).push(c);
        }
      });

      const wsIds = new Set(workspaces.map((w) => w.id));
      const crByWs = new Map();
      workspaces.forEach((w) => crByWs.set(w.id, []));
      const unassignedClassrooms = [];

      classrooms.forEach((cr) => {
        if (cr.workspace_id && wsIds.has(cr.workspace_id)) {
          crByWs.get(cr.workspace_id).push(cr);
        } else {
          unassignedClassrooms.push(cr);
        }
      });

      html += `<div class="sidebar-section">`;
      html += `<div class="sidebar-section-title"><span>Classrooms</span><button type="button" class="icon-btn" id="sidebar-all-cr-btn" title="View all classrooms">All</button></div>`;

      workspaces.forEach((ws) => {
        const list = crByWs.get(ws.id) || [];
        if (!list.length) return;
        html += `
          <div class="ws-folder">
            <div class="workspace-header"><span>📁 ${esc(ws.name)}</span></div>
            <div class="ws-children">
              ${list.map((cr) => renderClassroomBlock(cr, chatsByClassroom.get(cr.id) || [])).join("")}
            </div>
          </div>
        `;
      });

      if (unassignedClassrooms.length) {
        html += `<div class="unassigned-list">`;
        html += unassignedClassrooms
          .map((cr) => renderClassroomBlock(cr, chatsByClassroom.get(cr.id) || [], "unassigned-item"))
          .join("");
        html += `</div>`;
      }

      if (!classrooms.length) {
        html += `<div class="muted small" style="padding:4px 2px;">No classrooms yet</div>`;
      }
      html += `</div>`;
    }

    // 3. Independent Conversations Category
    const independentChats = currentMode === "classroom"
      ? modeChats.filter((c) => !c.classroom_id)
      : modeChats;

    const wsIds = new Set(workspaces.map((w) => w.id));
    const chatsByWs = new Map();
    workspaces.forEach((w) => chatsByWs.set(w.id, []));
    const unassignedChats = [];

    independentChats.forEach((c) => {
      if (c.workspace_id && wsIds.has(c.workspace_id)) {
        chatsByWs.get(c.workspace_id).push(c);
      } else {
        unassignedChats.push(c);
      }
    });

    html += `<div class="sidebar-section">`;
    html += `<div class="sidebar-section-title"><span>Independent Conversations</span></div>`;

    workspaces.forEach((ws) => {
      const wsChats = chatsByWs.get(ws.id) || [];
      html += `
        <div class="ws-folder">
          <div class="workspace-header">
            <span>📁 ${esc(ws.name)}</span>
            <span>
              <button type="button" class="icon-btn" data-add-ws-chat="${esc(ws.id)}" title="New independent chat in workspace">+</button>
              <button type="button" class="icon-btn" data-rename-ws="${esc(ws.id)}" data-ws-name="${esc(ws.name)}" title="Rename">✎</button>
              <button type="button" class="icon-btn" data-del-ws="${esc(ws.id)}" title="Delete workspace">✕</button>
            </span>
          </div>
          <div class="ws-children">
            ${wsChats.length ? wsChats.map((c) => renderChatRow(c)).join("") : `<div class="muted small" style="padding:6px 8px;">No chats</div>`}
          </div>
        </div>
      `;
    });

    if (unassignedChats.length) {
      html += `<div class="unassigned-list">`;
      html += unassignedChats.map((c) => renderChatRow(c, "unassigned-item")).join("");
      html += `</div>`;
    } else if (!workspaces.length) {
      html += `<div class="muted small" style="padding:4px 2px;">No independent conversations yet</div>`;
    }
    html += `</div>`;

    treeEl.innerHTML = html;

    const allCrBtn = document.getElementById("sidebar-all-cr-btn");
    if (allCrBtn) {
      allCrBtn.addEventListener("click", () => {
        if (onSelectClassroom) onSelectClassroom(null);
      });
    }

    treeEl.querySelectorAll("[data-open-cr]").forEach((el) => {
      el.addEventListener("click", (e) => {
        if (e.target.closest("[data-add-cr-chat]")) return;
        const crId = el.dataset.openCr;
        setActiveSelection({ chatId: null, classroomId: crId });
        if (onSelectClassroom) onSelectClassroom(crId);
      });
    });

    treeEl.querySelectorAll("[data-add-cr-chat]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        createChat({ classroomId: btn.dataset.addCrChat });
      });
    });

    treeEl.querySelectorAll("[data-chat-id]").forEach((el) => {
      el.addEventListener("click", (e) => {
        if (e.target.closest("[data-del-chat]")) return;
        const cid = el.dataset.chatId;
        setActiveSelection({ chatId: cid, classroomId: null });
        onSelectChat(cid);
      });
    });

    treeEl.querySelectorAll("[data-del-chat]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const cid = btn.dataset.delChat;
        const ok = await showConfirmModal({
          title: "Delete Chat",
          message: "Delete this chat and its indexed RAG history?",
          confirmLabel: "Delete",
          danger: true,
        });
        if (!ok) return;
        await apiFetch(`/api/chats/${encodeURIComponent(cid)}`, { method: "DELETE" });
        if (activeChatId === cid) {
          activeChatId = null;
          onSelectChat(null);
        }
        await refresh();
      });
    });

    treeEl.querySelectorAll("[data-add-ws-chat]").forEach((btn) => {
      btn.addEventListener("click", () => createChat({ workspaceId: btn.dataset.addWsChat }));
    });

    treeEl.querySelectorAll("[data-rename-ws]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await showFormModal({
          title: "Rename Workspace",
          submitLabel: "Rename",
          fields: [{ name: "name", label: "Workspace Name", value: btn.dataset.wsName || "", required: true }],
        });
        if (!res || !res.name.trim()) return;
        await apiFetch(`/api/workspaces/${encodeURIComponent(btn.dataset.renameWs)}`, {
          method: "PATCH",
          body: JSON.stringify({ name: res.name.trim() }),
        });
        await refresh();
      });
    });

    treeEl.querySelectorAll("[data-del-ws]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const ok = await showConfirmModal({
          title: "Delete Workspace",
          message: "Delete this workspace folder? (Items inside become unassigned.)",
          confirmLabel: "Delete",
          danger: true,
        });
        if (!ok) return;
        await apiFetch(`/api/workspaces/${encodeURIComponent(btn.dataset.delWs)}`, { method: "DELETE" });
        await refresh();
      });
    });
  }

  async function createChat({ workspaceId = null, classroomId = null } = {}) {
    const defaultTitle = currentMode === "classroom" ? "New Classroom Chat" : "New Research Chat";
    const created = await apiFetch("/api/chats", {
      method: "POST",
      body: JSON.stringify({
        title: defaultTitle,
        mode: classroomId ? "classroom" : currentMode,
        workspace_id: classroomId ? null : workspaceId,
        classroom_id: classroomId,
      }),
    });
    setActiveSelection({ chatId: created.id, classroomId: null });
    await refresh();
    onSelectChat(created.id);
  }

  if (newClassroomBtn) {
    newClassroomBtn.addEventListener("click", () => {
      if (onCreateClassroomClick) onCreateClassroomClick(workspaces);
    });
  }

  if (newChatBtn) {
    newChatBtn.addEventListener("click", () => createChat());
  }

  if (newWsBtn) {
    newWsBtn.addEventListener("click", async () => {
      const res = await showFormModal({
        title: "Create Workspace",
        submitLabel: "Create Workspace",
        fields: [{ name: "name", label: "Workspace Name", required: true, placeholder: "e.g. Fall Semester" }],
      });
      if (!res || !res.name.trim()) return;
      await apiFetch("/api/workspaces", {
        method: "POST",
        body: JSON.stringify({ name: res.name.trim() }),
      });
      await refresh();
    });
  }

  return {
    refresh,
    setMode,
    setActiveSelection,
    getWorkspaces: () => workspaces,
    getClassrooms: () => classrooms,
    getChats: () => chats,
    getModeChats,
  };
}
