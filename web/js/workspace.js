import { apiFetch } from "./api.js?v=0.4.3";
import { esc, formatDisplayDate, renameChatWithDuplicatePrompt, showConfirmModal, showContextMenu, showFormModal } from "./shell.js?v=0.4.3";

export function initWorkspaceModule({
  onSelectChat,
  onSelectClassroom,
  onCreateClassroomClick,
  onWorkspacesUpdated,
  onChatRenamed,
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
  const expandedWorkspaces = new Set();
  const expandedClassrooms = new Set();
  const WS_PREVIEW_LIMIT = 3;

  function getModeChats() {
    return chats
      .filter((c) => (c.mode || "exploration") === currentMode)
      .sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
  }

  function updateModeControls() {
    if (currentMode === "classroom") {
      if (newClassroomBtn) newClassroomBtn.classList.add("hidden");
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
    const hoverInfo = `${c.title} · ${isClassroom ? "Classroom" : "Research"} · Updated ${formatDisplayDate(c.updated_at)} (Right-click for options)`;
    return `
      <div class="chat-item ${extraClass} ${isActive ? "active" : ""}" data-chat-id="${esc(c.id)}" title="${esc(hoverInfo)}">
        <span class="${pillClass}" title="${isClassroom ? "Classroom Mode" : "Research Mode"}">${modeTag}</span>
        <span class="chat-item-title">${esc(c.title)}</span>
        <span class="chat-item-actions">
          <button type="button" class="icon-btn" data-rename-chat="${esc(c.id)}" data-chat-title="${esc(c.title)}" title="Rename chat">✎</button>
          <button type="button" class="icon-btn" data-dup-chat="${esc(c.id)}" title="Duplicate chat">⧉</button>
          <button type="button" class="icon-btn" data-del-chat="${esc(c.id)}" title="Delete chat">✕</button>
        </span>
      </div>
    `;
  }

  function renderClassroomBlock(cr, crChats, extraClass = "") {
    const isActive = cr.id === activeClassroomId && !activeChatId;
    const hasActiveChat = crChats.some((c) => c.id === activeChatId);
    if (hasActiveChat) expandedClassrooms.add(cr.id);
    const isExpanded = expandedClassrooms.has(cr.id);
    const caret = isExpanded ? "▾" : "▸";
    const crHover = `${cr.name} (${cr.member_role || "member"}) · ${cr.member_count || 1} members, ${cr.resource_count || 0} resources, ${crChats.length} chats (Right-click for options)`;
    const unreadCount = Number(cr.unread_count || 0);
    const notifBadge = unreadCount > 0
      ? `<span class="notif-badge" title="${unreadCount} new item(s) since your last visit">${unreadCount}</span>`
      : "";
    return `
      <div class="classroom-block ${extraClass}">
        <div class="classroom-row ${isActive ? "active" : ""}" data-open-cr="${esc(cr.id)}" title="${esc(crHover)}">
          ${crChats.length
            ? `<button type="button" class="icon-btn classroom-toggle-btn" data-toggle-cr="${esc(cr.id)}" title="Toggle classroom chats (${crChats.length})">${caret}</button>`
            : `<span class="classroom-toggle-spacer"></span>`}
          <span class="chat-item-title">${esc(cr.name)}${notifBadge}</span>
          <span style="display:inline-flex;align-items:center;gap:2px;">
            ${crChats.length ? `<span class="small muted" title="${crChats.length} chat(s) in this classroom">${crChats.length}</span>` : ""}
            <button type="button" class="icon-btn" data-add-cr-chat="${esc(cr.id)}" title="New chat in classroom">+</button>
          </span>
        </div>
        ${crChats.length && isExpanded ? `
          <div class="classroom-nested-chats">
            ${crChats.map((c) => renderChatRow(c)).join("")}
          </div>
        ` : ""}
      </div>
    `;
  }

  function renderWorkspaceChatList(ws, wsChats, emptyLabel) {
    const activeIdx = wsChats.findIndex((c) => c.id === activeChatId);
    if (activeIdx >= WS_PREVIEW_LIMIT) {
      expandedWorkspaces.add(ws.id);
    }
    const isExpanded = expandedWorkspaces.has(ws.id);
    const hasOverflow = wsChats.length > WS_PREVIEW_LIMIT;
    const visibleChats = (!hasOverflow || isExpanded) ? wsChats : wsChats.slice(0, WS_PREVIEW_LIMIT);
    const hiddenCount = wsChats.length - visibleChats.length;
    const toggleBtn = hasOverflow
      ? `<button type="button" class="ws-expand-btn" data-toggle-ws="${esc(ws.id)}">${isExpanded ? "▴ Show fewer" : `▾ Show ${hiddenCount} more`}</button>`
      : "";
    return `
      <div class="ws-children">
        ${visibleChats.length ? visibleChats.map((c) => renderChatRow(c)).join("") : `<div class="muted small" style="padding:6px 8px;">${esc(emptyLabel)}</div>`}
        ${toggleBtn}
      </div>
    `;
  }

  function render() {
    updateModeControls();
    const modeChats = getModeChats();
    let html = "";

    if (currentMode === "classroom") {
      // 1. Recent classroom-mode chats first — bare list with no header or counter
      const recent7 = modeChats.slice(0, 7);
      if (recent7.length > 0) {
        html += `<div class="sidebar-section recent-chats-bare">`;
        html += `<div class="unassigned-list">${recent7.map((c) => renderChatRow(c, "unassigned-item")).join("")}</div>`;
        html += `</div>`;
      }

      // 2. Classrooms Category (with nested dropdown of classroom chats sorted by recency)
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

    // Independent Conversations (Classroom mode) OR Conversations (Research mode; no recent-chats block)
    const scopedChats = currentMode === "classroom"
      ? modeChats.filter((c) => !c.classroom_id)
      : modeChats;

    const wsIds = new Set(workspaces.map((w) => w.id));
    const chatsByWs = new Map();
    workspaces.forEach((w) => chatsByWs.set(w.id, []));
    const unassignedChats = [];

    scopedChats.forEach((c) => {
      if (c.workspace_id && wsIds.has(c.workspace_id)) {
        chatsByWs.get(c.workspace_id).push(c);
      } else {
        unassignedChats.push(c);
      }
    });

    const convTitle = currentMode === "classroom" ? "Independent Conversations" : "Conversations";
    html += `<div class="sidebar-section">`;
    html += `<div class="sidebar-section-title"><span>${convTitle}</span></div>`;
    if (currentMode === "classroom") {
      html += `
        <div class="sidebar-inline-actions">
          <button type="button" id="sidebar-inline-ws-btn" class="btn btn-secondary btn-sm" title="Create a sidebar workspace folder to organize classrooms and chats">+ Workspace</button>
          <button type="button" id="sidebar-inline-chat-btn" class="btn btn-primary btn-sm" title="Start a new independent Classroom-mode conversation">+ Chat</button>
        </div>
      `;
    }

    // All workspaces pinned at the top of this section above all unassigned conversations
    workspaces.forEach((ws) => {
      const wsChats = chatsByWs.get(ws.id) || [];
      html += `
        <div class="ws-folder">
          <div class="workspace-header" data-ws-header="${esc(ws.id)}" data-ws-name="${esc(ws.name)}" title="Workspace '${esc(ws.name)}' (${wsChats.length} chat${wsChats.length === 1 ? "" : "s"} — Right-click for options)">
            <span>📁 ${esc(ws.name)}</span>
            <span>
              <button type="button" class="icon-btn" data-add-ws-chat="${esc(ws.id)}" title="New chat in workspace">+</button>
              <button type="button" class="icon-btn" data-rename-ws="${esc(ws.id)}" data-ws-name="${esc(ws.name)}" title="Rename workspace">✎</button>
              <button type="button" class="icon-btn" data-del-ws="${esc(ws.id)}" title="Delete workspace">✕</button>
            </span>
          </div>
          ${renderWorkspaceChatList(ws, wsChats, "No chats")}
        </div>
      `;
    });

    if (unassignedChats.length) {
      html += `<div class="unassigned-list">`;
      html += unassignedChats.map((c) => renderChatRow(c, "unassigned-item")).join("");
      html += `</div>`;
    } else if (!workspaces.length) {
      const emptyMsg = currentMode === "classroom" ? "No independent conversations yet" : "No conversations yet";
      html += `<div class="muted small" style="padding:4px 2px;">${emptyMsg}</div>`;
    }
    html += `</div>`;

    treeEl.innerHTML = html;

    const allCrBtn = document.getElementById("sidebar-all-cr-btn");
    if (allCrBtn) {
      allCrBtn.addEventListener("click", () => {
        if (onSelectClassroom) onSelectClassroom(null);
      });
    }

    const inlineWsBtn = document.getElementById("sidebar-inline-ws-btn");
    if (inlineWsBtn) {
      inlineWsBtn.addEventListener("click", promptCreateWorkspace);
    }
    const inlineChatBtn = document.getElementById("sidebar-inline-chat-btn");
    if (inlineChatBtn) {
      inlineChatBtn.addEventListener("click", () => createChat());
    }

    treeEl.querySelectorAll("[data-toggle-cr]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const crId = btn.dataset.toggleCr;
        if (expandedClassrooms.has(crId)) expandedClassrooms.delete(crId);
        else expandedClassrooms.add(crId);
        render();
      });
    });

    treeEl.querySelectorAll("[data-toggle-ws]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const wsId = btn.dataset.toggleWs;
        if (expandedWorkspaces.has(wsId)) expandedWorkspaces.delete(wsId);
        else expandedWorkspaces.add(wsId);
        render();
      });
    });

    const chatById = new Map(chats.map((c) => [c.id, c]));
    const crById = new Map(classrooms.map((cr) => [cr.id, cr]));

    treeEl.querySelectorAll("[data-open-cr]").forEach((el) => {
      el.addEventListener("click", (e) => {
        if (e.target.closest("[data-add-cr-chat]") || e.target.closest("[data-toggle-cr]")) return;
        const crId = el.dataset.openCr;
        setActiveSelection({ chatId: null, classroomId: crId });
        if (onSelectClassroom) onSelectClassroom(crId);
      });
      el.addEventListener("contextmenu", (e) => {
        const crId = el.dataset.openCr;
        const cr = crById.get(crId);
        const items = [
          {
            label: "Open Classroom",
            onClick: () => {
              setActiveSelection({ chatId: null, classroomId: crId });
              if (onSelectClassroom) onSelectClassroom(crId);
            },
          },
          {
            label: "New Classroom Chat",
            icon: "+",
            onClick: () => createChat({ classroomId: crId }),
          },
        ];
        if (cr && cr.join_code) {
          items.push({
            label: `Copy Join Code (${cr.join_code})`,
            icon: "📋",
            onClick: () => navigator.clipboard?.writeText(cr.join_code).catch(() => {}),
          });
        }
        showContextMenu(e, items);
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
        if (e.target.closest("[data-del-chat], [data-rename-chat], [data-dup-chat]")) return;
        const cid = el.dataset.chatId;
        setActiveSelection({ chatId: cid, classroomId: null });
        onSelectChat(cid);
      });
      el.addEventListener("contextmenu", (e) => {
        const cid = el.dataset.chatId;
        const chatObj = chatById.get(cid);
        showContextMenu(e, [
          {
            label: "Open Conversation",
            icon: "💬",
            onClick: () => {
              setActiveSelection({ chatId: cid, classroomId: null });
              onSelectChat(cid);
            },
          },
          {
            label: "Rename",
            icon: "✎",
            onClick: async () => {
              const updated = await renameChatWithDuplicatePrompt(cid, (chatObj && chatObj.title) || "");
              if (!updated) return;
              await refresh();
              if (onChatRenamed) onChatRenamed(updated);
            },
          },
          {
            label: "Duplicate",
            icon: "⧉",
            onClick: async () => {
              const dup = await apiFetch(`/api/chats/${encodeURIComponent(cid)}/duplicate`, { method: "POST" });
              setActiveSelection({ chatId: dup.id, classroomId: null });
              await refresh();
              onSelectChat(dup.id);
            },
          },
          { separator: true },
          {
            label: "Delete Conversation",
            icon: "🗑",
            danger: true,
            onClick: async () => {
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
            },
          },
        ]);
      });
    });

    treeEl.querySelectorAll("[data-ws-header]").forEach((el) => {
      el.addEventListener("contextmenu", (e) => {
        const wsId = el.dataset.wsHeader;
        const wsName = el.dataset.wsName || "";
        showContextMenu(e, [
          {
            label: "New Chat in Workspace",
            icon: "+",
            onClick: () => createChat({ workspaceId: wsId }),
          },
          {
            label: "Rename Workspace",
            icon: "✎",
            onClick: async () => {
              const res = await showFormModal({
                title: "Rename Workspace",
                submitLabel: "Rename",
                fields: [{ name: "name", label: "Workspace Name", value: wsName, required: true }],
              });
              if (!res || !res.name.trim()) return;
              await apiFetch(`/api/workspaces/${encodeURIComponent(wsId)}`, {
                method: "PATCH",
                body: JSON.stringify({ name: res.name.trim() }),
              });
              await refresh();
            },
          },
          { separator: true },
          {
            label: "Delete Workspace",
            icon: "🗑",
            danger: true,
            onClick: async () => {
              const ok = await showConfirmModal({
                title: "Delete Workspace",
                message: "Delete this workspace folder? (Items inside become unassigned.)",
                confirmLabel: "Delete",
                danger: true,
              });
              if (!ok) return;
              await apiFetch(`/api/workspaces/${encodeURIComponent(wsId)}`, { method: "DELETE" });
              await refresh();
            },
          },
        ]);
      });
    });

    treeEl.querySelectorAll("[data-rename-chat]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const updated = await renameChatWithDuplicatePrompt(btn.dataset.renameChat, btn.dataset.chatTitle || "");
        if (!updated) return;
        await refresh();
        if (onChatRenamed) onChatRenamed(updated);
      });
    });

    treeEl.querySelectorAll("[data-dup-chat]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const cid = btn.dataset.dupChat;
        const dup = await apiFetch(`/api/chats/${encodeURIComponent(cid)}/duplicate`, {
          method: "POST",
        });
        setActiveSelection({ chatId: dup.id, classroomId: null });
        await refresh();
        onSelectChat(dup.id);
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

  async function promptCreateWorkspace() {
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
    newWsBtn.addEventListener("click", promptCreateWorkspace);
  }

  return {
    refresh,
    setMode,
    setActiveSelection,
    createChat,
    getWorkspaces: () => workspaces,
    getClassrooms: () => classrooms,
    getChats: () => chats,
    getModeChats,
  };
}
