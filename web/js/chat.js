import { apiFetch, streamChatSSE } from "./api.js?v=0.4.3";
import {
  bindCodeCopyButtons,
  esc,
  formatBytes,
  formatDisplayDate,
  renameChatWithDuplicatePrompt,
  renderMarkdownSafe,
  renderThemeIcon,
  showConfirmModal,
  showContextMenu,
  showFormModal,
} from "./shell.js?v=0.4.3";

export function initChatModule({ onChatListMutated, onBackFromChat, onOpenChat }) {
  const emptyState = document.getElementById("no-chat-selected");
  const emptyTitleEl = document.getElementById("empty-state-title");
  const emptyDescEl = document.getElementById("empty-state-desc");
  const container = document.getElementById("active-chat-container");
  const backBtn = document.getElementById("chat-back-btn");
  const titleEl = document.getElementById("active-chat-title");
  const renameChatBtn = document.getElementById("chat-rename-btn");
  const dupChatBtn = document.getElementById("chat-duplicate-btn");
  const modeBadge = document.getElementById("active-chat-mode-badge");
  const wsSelect = document.getElementById("chat-workspace-select");
  const providerSelect = document.getElementById("chat-provider-select");
  const providerDotEl = document.getElementById("chat-provider-dot");
  const modelSelect = document.getElementById("chat-model-select");
  const linkRepoBtn = document.getElementById("chat-link-repo-btn");
  const compactBtn = document.getElementById("chat-compact-btn");
  const infoStrip = document.getElementById("chat-info-strip");
  const reposBar = document.getElementById("chat-repos-bar");
  const messagesEl = document.getElementById("chat-messages");
  const composer = document.getElementById("chat-composer");
  const replyContextBar = document.getElementById("reply-context-bar");
  const fileInput = document.getElementById("chat-file-input");
  const attachDropdownWrap = document.getElementById("chat-attach-dropdown-wrap");
  const attachDropdownBtn = document.getElementById("chat-attach-dropdown-btn");
  const filesDropdownEl = document.getElementById("chat-files-dropdown");
  const uploadRagBtn = document.getElementById("chat-upload-rag-btn");
  const webSearchBtn = document.getElementById("chat-web-search-btn");
  const stagedRow = document.getElementById("staged-attachments-row");
  const promptInput = document.getElementById("chat-prompt-input");
  const stopBtn = document.getElementById("chat-stop-btn");
  const sendBtn = document.getElementById("chat-send-btn");

  let currentChat = null;
  let renderedMessages = [];
  let renderedMap = new Map();
  let isStreaming = false;
  let activeAbortController = null;
  let providerList = [];
  let providerMap = new Map();
  let modelMap = new Map();
  let chatAttachments = [];
  let selectedAttachmentIds = new Set();
  let availableClassroomFiles = { is_classroom: false, materials: [], repositories: [], independent_files: [] };
  let selectedContextRefs = new Map();
  let filesDropdownOpen = false;
  let pendingReplyQuote = null;
  let lastSelectionQuote = null;
  let pendingUploadMode = "attach";
  let onFileUploadedHook = null;
  let webSearchEnabled = false;
  let webSearchAdminAvailable = true;

  let selectionPopup = document.getElementById("selection-popup");
  if (!selectionPopup) {
    selectionPopup = document.createElement("div");
    selectionPopup.id = "selection-popup";
    selectionPopup.className = "selection-popup hidden";
    selectionPopup.innerHTML = `
      <button type="button" class="selection-popup-btn" data-sel-reply>Reply</button>
      <button type="button" class="selection-popup-btn" data-sel-copy>Copy</button>
    `;
    document.body.appendChild(selectionPopup);
  }

  function updateProviderStatusDot(providerId) {
    if (!providerDotEl) return;
    if (!providerId) {
      providerDotEl.className = "status-dot status-dot-offline";
      providerDotEl.title = "No provider connected";
      providerDotEl.setAttribute("aria-label", "No provider connected");
      return;
    }
    const p = providerMap.get(providerId);
    if (!p || !p.configured || !p.connected) {
      providerDotEl.className = "status-dot status-dot-offline";
      const label = `${providerId} disconnected`;
      providerDotEl.title = label;
      providerDotEl.setAttribute("aria-label", label);
    } else {
      providerDotEl.className = "status-dot status-dot-connected";
      const label = `${providerId} connected`;
      providerDotEl.title = label;
      providerDotEl.setAttribute("aria-label", label);
    }
  }

  function updateWebSearchBtn() {
    if (!webSearchBtn) return;
    const iconHtml = renderThemeIcon("web-search", "Web Search");
    if (!webSearchAdminAvailable) {
      webSearchBtn.disabled = true;
      webSearchBtn.innerHTML = `${iconHtml}<span>Web Search: Disabled by Admin</span>`;
      webSearchBtn.title = "Disabled for this mode in Admin MCP Tools settings.";
      webSearchBtn.classList.remove("btn-toggle-active");
      return;
    }
    webSearchBtn.disabled = false;
    const selModel = (modelSelect.value || "").trim();
    const mInfo = selModel ? modelMap.get(selModel) : null;
    const noTools = Boolean(mInfo && mInfo.capabilities && mInfo.capabilities.tools === false);
    webSearchBtn.innerHTML = `${iconHtml}<span>${webSearchEnabled ? "Web Search: On" : "Web Search: Off"}</span>`;
    webSearchBtn.title = noTools
      ? "Selected model does not support native tool calling."
      : "Let tool-capable models draft search queries when helpful.";
    webSearchBtn.classList.toggle("btn-toggle-active", webSearchEnabled);
  }

  async function refreshMcpAvailability(mode) {
    try {
      const data = await apiFetch(`/api/mcp/availability?mode=${encodeURIComponent(mode || "research")}`);
      webSearchAdminAvailable = Boolean(data.web_search_available);
    } catch {
      webSearchAdminAvailable = false;
    }
    if (!webSearchAdminAvailable) {
      webSearchEnabled = false;
    }
    updateWebSearchBtn();
  }

  function setModeUI(mode) {
    if (mode === "classroom") {
      emptyTitleEl.textContent = "No Classroom Chat Selected";
      emptyDescEl.textContent =
        "Create or select a Classroom chat from the left sidebar to study grounded in your materials.";
    } else {
      emptyTitleEl.textContent = "No Research Chat Selected";
      emptyDescEl.textContent =
        "Create or select a Research chat from the left sidebar for open-domain inquiry and exploration.";
    }
  }

  function showInfo(msg, { isError = false } = {}) {
    if (!msg) {
      infoStrip.classList.add("hidden");
      infoStrip.classList.remove("info-error");
      infoStrip.textContent = "";
    } else {
      infoStrip.textContent = msg;
      infoStrip.classList.toggle("info-error", Boolean(isError));
      infoStrip.classList.remove("hidden");
    }
  }

  function getSelectedAttachments() {
    const byId = new Map(chatAttachments.map((a) => [a.id, a]));
    const out = [];
    selectedAttachmentIds.forEach((id) => {
      const att = byId.get(id);
      if (att) out.push(att);
    });
    return out;
  }

  function getSelectedContextRefsList() {
    return Array.from(selectedContextRefs.values());
  }

  function updateAttachTriggerLabel() {
    if (!attachDropdownBtn) return;
    const count = getSelectedAttachments().length + selectedContextRefs.size;
    attachDropdownBtn.textContent = count > 0 ? `📎 Files (${count}) ▾` : "📎 Files ▾";
    attachDropdownBtn.classList.toggle("btn-toggle-active", count > 0);
    attachDropdownBtn.setAttribute("aria-expanded", filesDropdownOpen ? "true" : "false");
  }

  function closeFilesDropdown() {
    filesDropdownOpen = false;
    if (filesDropdownEl) filesDropdownEl.classList.add("hidden");
    updateAttachTriggerLabel();
  }

  function renderStagedAttachments() {
    updateAttachTriggerLabel();
    if (!stagedRow) return;
    const selected = getSelectedAttachments();
    const sharedRefs = getSelectedContextRefsList();
    if (!selected.length && !sharedRefs.length) {
      stagedRow.classList.add("hidden");
      stagedRow.innerHTML = "";
      return;
    }
    stagedRow.classList.remove("hidden");
    const chatChipsHtml = selected
      .map(
        (a) => `
          <span class="staged-chip" data-staged-id="${esc(a.id)}" title="${esc(`${a.original_filename} (${formatBytes(a.size_bytes)})${a.rag_indexed ? " · Indexed in RAG" : ""} — Right-click for options`)}">
            <span>📎 <strong>${esc(a.original_filename)}</strong></span>
            <span class="small muted">${esc(formatBytes(a.size_bytes))}</span>
            ${a.rag_indexed ? `<span class="chip-tag chip-tag-rag">RAG</span>` : ""}
            <button type="button" class="icon-btn" data-detach-staged="${esc(a.id)}" title="Detach from next message">✕</button>
          </span>
        `
      )
      .join("");
    const sharedChipsHtml = sharedRefs
      .map(
        (ref) => `
          <span class="staged-chip" title="${esc(`${ref.label} (${ref.source_type})`)}">
            <span>📄 <strong>${esc(ref.label)}</strong></span>
            <span class="chip-tag">${esc(ref.source_type === "material" ? "Material" : (ref.source_type === "repository" ? "Repo" : "Classroom"))}</span>
            <button type="button" class="icon-btn" data-detach-ref="${esc(ref.key)}" title="Detach from next message">✕</button>
          </span>
        `
      )
      .join("");
    stagedRow.innerHTML = `<span class="small muted">Attached:</span>${chatChipsHtml}${sharedChipsHtml}`;

    stagedRow.querySelectorAll("[data-detach-staged]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        selectedAttachmentIds.delete(btn.dataset.detachStaged);
        renderStagedAttachments();
        if (filesDropdownOpen) renderFilesDropdown();
      });
    });

    stagedRow.querySelectorAll("[data-detach-ref]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        selectedContextRefs.delete(btn.dataset.detachRef);
        renderStagedAttachments();
        if (filesDropdownOpen) renderFilesDropdown();
      });
    });

    stagedRow.querySelectorAll("[data-staged-id]").forEach((chip) => {
      chip.addEventListener("contextmenu", (e) => {
        const aid = chip.dataset.stagedId;
        const att = chatAttachments.find((x) => x.id === aid);
        if (!att) return;
        const items = [
          {
            label: "Detach from Message",
            icon: "✕",
            onClick: () => {
              selectedAttachmentIds.delete(aid);
              renderStagedAttachments();
              if (filesDropdownOpen) renderFilesDropdown();
            },
          },
        ];
        if (!att.rag_indexed) {
          items.push({
            label: "Index into RAG",
            icon: "📚",
            onClick: () => indexSingleAttachment(aid),
          });
        }
        items.push({ separator: true });
        items.push({
          label: "Delete Upload from Conversation",
          icon: "🗑",
          danger: true,
          onClick: () => deleteAttachmentById(aid),
        });
        showContextMenu(e, items);
      });
    });
  }

  async function indexSingleAttachment(aid) {
    if (!currentChat) return;
    try {
      const res = await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/rag/ingest`, {
        method: "POST",
        body: JSON.stringify({ attachment_id: aid }),
      });
      showInfo(res.indexed ? `Indexed '${res.file_name}' (${res.chunk_count} chunks, ${res.total_tokens} tokens).` : res.message);
      await loadChatAttachments(currentChat.id);
    } catch (err) {
      showInfo(`Ingest failed: ${err.message}`, { isError: true });
    }
  }

  async function deleteAttachmentById(aid, { skipConfirm = false } = {}) {
    if (!currentChat) return false;
    if (!skipConfirm) {
      const att = chatAttachments.find((x) => x.id === aid);
      const ok = await showConfirmModal({
        title: "Delete File from Conversation",
        message: `Remove '${att ? att.original_filename : "this file"}' from this conversation?`,
        confirmLabel: "Delete File",
        danger: true,
      });
      if (!ok) return false;
    }
    await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/attachments/${encodeURIComponent(aid)}`, {
      method: "DELETE",
    });
    selectedAttachmentIds.delete(aid);
    await loadChatAttachments(currentChat.id);
    return true;
  }

  function renderFilesDropdown() {
    if (!filesDropdownEl) return;
    const recent6 = chatAttachments.slice(0, 6);
    const listHtml = recent6.length
      ? recent6
          .map((a) => {
            const isSelected = selectedAttachmentIds.has(a.id);
            const tip = `${a.original_filename} · ${formatBytes(a.size_bytes)} · Uploaded ${formatDisplayDate(a.created_at)}${a.rag_indexed ? " · Indexed in RAG" : ""}`;
            return `
              <div class="files-dropdown-item" data-dd-file-id="${esc(a.id)}" title="${esc(tip)}">
                <button type="button" class="select-box ${isSelected ? "selected" : ""}" data-dd-toggle="${esc(a.id)}" aria-pressed="${isSelected ? "true" : "false"}" title="${isSelected ? "Selected for message (click to unselect)" : "Click to attach to message"}"></button>
                <span class="files-dropdown-name" data-dd-toggle="${esc(a.id)}">${esc(a.original_filename)}</span>
                ${a.rag_indexed ? `<span class="chip-tag chip-tag-rag" title="Indexed in conversation RAG">RAG</span>` : ""}
                <button type="button" class="icon-btn files-dropdown-del" data-dd-del="${esc(a.id)}" title="Delete file upload from conversation">✕</button>
              </div>
            `;
          })
          .join("")
      : `<div class="files-dropdown-empty small muted">No files uploaded in this conversation yet.</div>`;

    const totalCountLabel = chatAttachments.length ? ` (${chatAttachments.length})` : "";
    filesDropdownEl.innerHTML = `
      <div class="files-dropdown-header">
        <span class="small muted">Recent Files${chatAttachments.length > 6 ? " (6 of " + chatAttachments.length + ")" : ""}</span>
        <button type="button" class="btn btn-secondary btn-sm" id="dropdown-upload-file-btn" title="Upload a new file and attach it to your next message">+ Upload</button>
      </div>
      <div class="files-dropdown-list">${listHtml}</div>
      <div class="files-dropdown-footer">
        <button type="button" class="files-menu-link" id="open-file-menu-btn" title="Manage all conversation files, message attachments, and RAG indexing">Open file menu${totalCountLabel} →</button>
      </div>
    `;

    const uploadBtn = filesDropdownEl.querySelector("#dropdown-upload-file-btn");
    if (uploadBtn) {
      uploadBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeFilesDropdown();
        pendingUploadMode = "attach";
        fileInput.value = "";
        fileInput.click();
      });
    }

    filesDropdownEl.querySelectorAll("[data-dd-toggle]").forEach((el) => {
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        const aid = el.dataset.ddToggle;
        if (selectedAttachmentIds.has(aid)) selectedAttachmentIds.delete(aid);
        else selectedAttachmentIds.add(aid);
        renderStagedAttachments();
        renderFilesDropdown();
      });
    });

    filesDropdownEl.querySelectorAll("[data-dd-del]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        await deleteAttachmentById(btn.dataset.ddDel);
      });
    });

    filesDropdownEl.querySelectorAll("[data-dd-file-id]").forEach((row) => {
      row.addEventListener("contextmenu", (e) => {
        const aid = row.dataset.ddFileId;
        const att = chatAttachments.find((x) => x.id === aid);
        if (!att) return;
        const isSel = selectedAttachmentIds.has(aid);
        const items = [
          {
            label: isSel ? "Detach from Message" : "Attach to Message",
            icon: "📎",
            onClick: () => {
              if (isSel) selectedAttachmentIds.delete(aid);
              else selectedAttachmentIds.add(aid);
              renderStagedAttachments();
              if (filesDropdownOpen) renderFilesDropdown();
            },
          },
        ];
        if (!att.rag_indexed) {
          items.push({
            label: "Index into RAG",
            icon: "📚",
            onClick: () => indexSingleAttachment(aid),
          });
        }
        items.push({ separator: true });
        items.push({
          label: "Delete File",
          icon: "🗑",
          danger: true,
          onClick: () => deleteAttachmentById(aid),
        });
        showContextMenu(e, items);
      });
    });

    const openMenuBtn = filesDropdownEl.querySelector("#open-file-menu-btn");
    if (openMenuBtn) {
      openMenuBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeFilesDropdown();
        openFileManagerModal();
      });
    }
  }

  async function openFileManagerModal() {
    if (!currentChat) return;
    const chatId = currentChat.id;
    await loadChatAttachments(chatId);
    const draftAttachIds = new Set(selectedAttachmentIds);
    const draftRagIds = new Set(chatAttachments.filter((a) => a.rag_indexed).map((a) => a.id));
    const draftDeleteIds = new Set();

    const draftRefKeys = new Set(selectedContextRefs.keys());
    const draftSharedRagKeys = new Set();
    const sharedItemLookup = new Map();

    const registerSharedItem = (sourceType, sourceId, item) => {
      const key = `${sourceType}:${sourceId || ""}:${item.id}`;
      const label = sourceType === "material" ? item.title : item.original_filename;
      sharedItemLookup.set(key, {
        key,
        source_type: sourceType,
        source_id: sourceId || "",
        id: item.id,
        label,
        rag_indexed: Boolean(item.rag_indexed),
        meta: item,
      });
      if (item.rag_indexed) draftSharedRagKeys.add(key);
      return key;
    };

    const backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";
    backdrop.innerHTML = `
      <div class="modal-dialog modal-dialog-file-menu" role="dialog" aria-modal="true" aria-labelledby="file-menu-title">
        <div class="modal-header">
          <h3 id="file-menu-title">Conversation File Menu</h3>
          <button type="button" class="icon-btn" data-fm-close title="Close">✕</button>
        </div>
        <div id="fm-rag-summary" class="file-menu-rag-summary small muted">Loading RAG status...</div>
        <div class="file-menu-toolbar">
          <span class="small muted">Filled box = selected · Empty box = unselected · Grayed box = indexed in RAG · Red box = delete on Apply</span>
          <button type="button" class="btn btn-secondary btn-sm" id="fm-upload-btn" title="Upload a new file to this conversation">+ Upload File</button>
        </div>
        <div id="fm-table-wrap" class="file-menu-list-wrap"></div>
        <div id="fm-feedback" class="alert alert-error hidden" style="margin:8px 0 0;"></div>
        <div class="modal-actions">
          <button type="button" class="btn btn-secondary btn-sm" data-fm-close>Cancel</button>
          <button type="button" class="btn btn-primary btn-sm" id="fm-apply-btn">Apply changes</button>
        </div>
      </div>
    `;
    document.body.appendChild(backdrop);

    const summaryEl = backdrop.querySelector("#fm-rag-summary");
    const listWrapEl = backdrop.querySelector("#fm-table-wrap");
    const feedbackEl = backdrop.querySelector("#fm-feedback");
    const applyBtn = backdrop.querySelector("#fm-apply-btn");
    const uploadBtn = backdrop.querySelector("#fm-upload-btn");

    const closeModal = () => {
      onFileUploadedHook = null;
      backdrop.remove();
    };

    const loadRagSummary = async () => {
      try {
        const diag = await apiFetch(`/api/chats/${encodeURIComponent(chatId)}/rag/status`);
        const docCount = diag.active_document_count ?? diag.indexed_documents ?? 0;
        const epCount = diag.episodic_turn_count ?? diag.episodic_turns ?? 0;
        summaryEl.textContent =
          `RAG Status — Total Docs: ${docCount} (Local: ${diag.local_document_count ?? 0}, Classroom: ${diag.shared_classroom_docs ?? 0}, Repos: ${diag.shared_repository_docs ?? 0}) · Episodic: ${epCount} · Embedder: ${diag.embedding_model || "auto"}`;
      } catch {
        summaryEl.textContent = "RAG Status unavailable.";
      }
    };

    const renderSharedRows = (items, sourceType, sourceId) => {
      return items
        .map((item) => {
          const key = registerSharedItem(sourceType, sourceId, item);
          const isAtt = draftRefKeys.has(key);
          const isImmutableRag = Boolean(item.rag_indexed);
          const isRag = isImmutableRag || draftSharedRagKeys.has(key);
          const label = sourceType === "material" ? item.title : item.original_filename;
          const subText = sourceType === "material"
            ? `${item.material_type.replace("_", " ")} · ${item.source_origin}${item.visibility === "hidden" ? " · hidden" : ""}`
            : `${formatBytes(item.size_bytes)} · ${formatDisplayDate(item.created_at)}${item.visibility === "hidden" ? " · hidden" : ""}`;
          return `
            <tr>
              <td>
                <div class="file-menu-name" title="${esc(label)}">${esc(label)}</div>
                <div class="small muted">${esc(subText)}</div>
              </td>
              <td style="text-align:center;vertical-align:middle;">
                <button type="button" class="select-box ${isAtt ? "selected" : ""}" data-fm-ref-att="${esc(key)}" aria-pressed="${isAtt ? "true" : "false"}"></button>
              </td>
              <td style="text-align:center;vertical-align:middle;">
                <button type="button" class="select-box ${isRag ? "selected" : ""} ${isImmutableRag ? "immutable" : ""}" data-fm-ref-rag="${esc(key)}" ${isImmutableRag ? "disabled" : ""} aria-pressed="${isRag ? "true" : "false"}"></button>
              </td>
              <td style="text-align:center;vertical-align:middle;"><span class="small muted">—</span></td>
            </tr>
          `;
        })
        .join("");
    };

    const renderChatRows = () => {
      return chatAttachments
        .map((a) => {
          const isAtt = draftAttachIds.has(a.id);
          const isImmutableRag = Boolean(a.rag_indexed);
          const isRag = isImmutableRag || draftRagIds.has(a.id);
          const isDel = draftDeleteIds.has(a.id);
          return `
            <tr data-fm-row="${esc(a.id)}">
              <td>
                <div class="file-menu-name" title="${esc(a.original_filename)}">${esc(a.original_filename)}</div>
                <div class="small muted">${esc(formatBytes(a.size_bytes))} · ${esc(formatDisplayDate(a.created_at))} (chat upload)</div>
              </td>
              <td style="text-align:center;vertical-align:middle;">
                <button
                  type="button"
                  class="select-box ${isAtt ? "selected" : ""}"
                  data-fm-attach="${esc(a.id)}"
                  aria-label="Attach ${esc(a.original_filename)} to message"
                  aria-pressed="${isAtt ? "true" : "false"}"
                  title="${isAtt ? "Attached to next message (click to unselect)" : "Click to attach to next message"}"
                ></button>
              </td>
              <td style="text-align:center;vertical-align:middle;">
                <button
                  type="button"
                  class="select-box ${isRag ? "selected" : ""} ${isImmutableRag ? "immutable" : ""}"
                  data-fm-rag="${esc(a.id)}"
                  ${isImmutableRag ? "disabled" : ""}
                  aria-label="RAG index ${esc(a.original_filename)}"
                  aria-pressed="${isRag ? "true" : "false"}"
                  title="${isImmutableRag ? "Already indexed in RAG (cannot be removed once processed)" : (isRag ? "Queued for RAG indexing on Apply" : "Click to index into RAG on Apply")}"
                ></button>
              </td>
              <td style="text-align:center;vertical-align:middle;">
                <button
                  type="button"
                  class="select-box select-box-danger ${isDel ? "selected" : ""}"
                  data-fm-del="${esc(a.id)}"
                  aria-label="Mark ${esc(a.original_filename)} for deletion"
                  aria-pressed="${isDel ? "true" : "false"}"
                  title="${isDel ? "Marked for deletion on Apply" : "Select to delete on Apply"}"
                ></button>
              </td>
            </tr>
          `;
        })
        .join("");
    };

    const renderFileRows = () => {
      sharedItemLookup.clear();
      const isCr = Boolean(availableClassroomFiles && availableClassroomFiles.is_classroom);
      const mats = isCr ? (availableClassroomFiles.materials || []) : [];
      const repos = isCr ? (availableClassroomFiles.repositories || []) : [];
      const crFiles = isCr ? (availableClassroomFiles.independent_files || []) : [];

      const hasAny = chatAttachments.length || mats.length || crFiles.length || repos.some((r) => (r.files || []).length);
      if (!hasAny) {
        listWrapEl.innerHTML = `<div class="muted small" style="padding:18px 8px;text-align:center;">No files available in this conversation yet. Use "+ Upload File" above to add one.</div>`;
        return;
      }

      let rowsHtml = "";
      if (isCr) {
        // 1. Materials first
        if (mats.length) {
          rowsHtml += `<tr><td colspan="4" class="file-section-header">Course Materials</td></tr>`;
          rowsHtml += renderSharedRows(mats, "material", availableClassroomFiles.classroom_id);
        }
        // 2. Repositories next (each repo in its own section)
        repos.forEach((r) => {
          if (r.files && r.files.length) {
            rowsHtml += `<tr><td colspan="4" class="file-section-header">Repository: ${esc(r.name)}</td></tr>`;
            rowsHtml += renderSharedRows(r.files, "repository", r.id);
          }
        });
        // 3. Independent files last (classroom uploads + chat uploads)
        if (crFiles.length || chatAttachments.length) {
          rowsHtml += `<tr><td colspan="4" class="file-section-header">Independent Files</td></tr>`;
          if (crFiles.length) rowsHtml += renderSharedRows(crFiles, "classroom", availableClassroomFiles.classroom_id);
          if (chatAttachments.length) rowsHtml += renderChatRows();
        }
      } else {
        rowsHtml = renderChatRows();
      }

      listWrapEl.innerHTML = `
        <table class="data-table file-menu-table">
          <thead>
            <tr>
              <th>File</th>
              <th style="text-align:center;" title="Include item in your next message">Attach</th>
              <th style="text-align:center;" title="Index item into RAG (immutable once processed)">RAG</th>
              <th style="text-align:center;" title="Select conversation uploads to delete after applying changes">Delete</th>
            </tr>
          </thead>
          <tbody>
            ${rowsHtml}
          </tbody>
        </table>
      `;

      listWrapEl.querySelectorAll("[data-fm-attach]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const aid = btn.dataset.fmAttach;
          if (draftAttachIds.has(aid)) draftAttachIds.delete(aid);
          else draftAttachIds.add(aid);
          renderFileRows();
        });
      });

      listWrapEl.querySelectorAll("[data-fm-rag]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (btn.disabled) return;
          const aid = btn.dataset.fmRag;
          if (draftRagIds.has(aid)) draftRagIds.delete(aid);
          else draftRagIds.add(aid);
          renderFileRows();
        });
      });

      listWrapEl.querySelectorAll("[data-fm-del]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const aid = btn.dataset.fmDel;
          if (draftDeleteIds.has(aid)) draftDeleteIds.delete(aid);
          else draftDeleteIds.add(aid);
          renderFileRows();
        });
      });

      listWrapEl.querySelectorAll("[data-fm-ref-att]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const key = btn.dataset.fmRefAtt;
          if (draftRefKeys.has(key)) draftRefKeys.delete(key);
          else draftRefKeys.add(key);
          renderFileRows();
        });
      });

      listWrapEl.querySelectorAll("[data-fm-ref-rag]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (btn.disabled) return;
          const key = btn.dataset.fmRefRag;
          if (draftSharedRagKeys.has(key)) draftSharedRagKeys.delete(key);
          else draftSharedRagKeys.add(key);
          renderFileRows();
        });
      });
    };

    backdrop.querySelectorAll("[data-fm-close]").forEach((btn) => {
      btn.addEventListener("click", closeModal);
    });
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) closeModal();
    });

    uploadBtn.addEventListener("click", () => {
      pendingUploadMode = "attach";
      onFileUploadedHook = (uploadedAtt) => {
        if (uploadedAtt && uploadedAtt.id) {
          draftAttachIds.add(uploadedAtt.id);
        }
        renderFileRows();
        loadRagSummary();
      };
      fileInput.value = "";
      fileInput.click();
    });

    applyBtn.addEventListener("click", async () => {
      feedbackEl.classList.add("hidden");
      applyBtn.disabled = true;

      const toIngestChat = chatAttachments.filter((a) => !a.rag_indexed && draftRagIds.has(a.id));
      const toIngestShared = [];
      draftSharedRagKeys.forEach((key) => {
        const entry = sharedItemLookup.get(key);
        if (entry && !entry.rag_indexed) toIngestShared.push(entry);
      });
      const totalIngest = toIngestChat.length + toIngestShared.length;

      if (totalIngest > 0) {
        applyBtn.textContent = `Indexing (0/${totalIngest})...`;
      } else {
        applyBtn.textContent = "Applying...";
      }

      const validIds = new Set(chatAttachments.map((a) => a.id));
      selectedAttachmentIds = new Set([...draftAttachIds].filter((id) => validIds.has(id)));

      selectedContextRefs.clear();
      draftRefKeys.forEach((key) => {
        const entry = sharedItemLookup.get(key);
        if (entry) selectedContextRefs.set(key, entry);
      });
      renderStagedAttachments();

      const errors = [];
      let indexedCount = 0;
      let doneIngest = 0;

      for (const att of toIngestChat) {
        doneIngest += 1;
        applyBtn.textContent = `Indexing (${doneIngest}/${totalIngest})...`;
        try {
          const res = await apiFetch(`/api/chats/${encodeURIComponent(chatId)}/rag/ingest`, {
            method: "POST",
            body: JSON.stringify({ attachment_id: att.id }),
          });
          if (res.indexed) indexedCount += 1;
        } catch (err) {
          errors.push(`${att.original_filename}: ${err.message}`);
        }
      }

      for (const entry of toIngestShared) {
        doneIngest += 1;
        applyBtn.textContent = `Indexing (${doneIngest}/${totalIngest})...`;
        try {
          const res = await apiFetch(`/api/chats/${encodeURIComponent(chatId)}/rag/ingest`, {
            method: "POST",
            body: JSON.stringify({
              source_type: entry.source_type,
              source_id: entry.source_id,
              item_id: entry.id,
            }),
          });
          if (res.indexed) indexedCount += 1;
        } catch (err) {
          errors.push(`${entry.label}: ${err.message}`);
        }
      }

      // After previous tasks (attach & indexing) are completed, prompt user to verify deletion
      const toDelete = chatAttachments.filter((a) => draftDeleteIds.has(a.id));
      let deletedCount = 0;
      if (toDelete.length > 0) {
        const confirmHtml = toDelete.length === 1
          ? `<p style="margin:0;">Permanently delete <strong>${esc(toDelete[0].original_filename)}</strong> from this conversation?</p>`
          : `<p style="margin:0 0 6px;">Permanently delete the following ${toDelete.length} items from this conversation?</p><ul style="margin:0;padding-left:18px;">${toDelete.map((d) => `<li><strong>${esc(d.original_filename)}</strong></li>`).join("")}</ul>`;
        const confirmed = await showConfirmModal({
          title: "Confirm File Deletion",
          htmlMessage: confirmHtml,
          confirmLabel: `Delete (${toDelete.length})`,
          danger: true,
        });
        if (confirmed) {
          for (let i = 0; i < toDelete.length; i += 1) {
            applyBtn.textContent = `Deleting (${i + 1}/${toDelete.length})...`;
            try {
              await apiFetch(`/api/chats/${encodeURIComponent(chatId)}/attachments/${encodeURIComponent(toDelete[i].id)}`, {
                method: "DELETE",
              });
              selectedAttachmentIds.delete(toDelete[i].id);
              draftAttachIds.delete(toDelete[i].id);
              draftDeleteIds.delete(toDelete[i].id);
              deletedCount += 1;
            } catch (err) {
              errors.push(`Delete ${toDelete[i].original_filename}: ${err.message}`);
            }
          }
        }
      }

      await loadChatAttachments(chatId);
      if (errors.length) {
        feedbackEl.textContent = `Some operations failed: ${errors.join("; ")}`;
        feedbackEl.classList.remove("hidden");
        applyBtn.disabled = false;
        applyBtn.textContent = "Apply changes";
        renderFileRows();
        loadRagSummary();
        return;
      }

      const notes = [];
      if (indexedCount > 0) notes.push(`Indexed ${indexedCount} item${indexedCount === 1 ? "" : "s"} into RAG`);
      if (deletedCount > 0) notes.push(`Deleted ${deletedCount} file${deletedCount === 1 ? "" : "s"}`);
      if (notes.length) showInfo(`${notes.join(" · ")}.`);
      closeModal();
    });

    renderFileRows();
    loadRagSummary();
  }

  async function loadLinkedRepos(chatId) {
    if (!reposBar) return;
    if (!chatId) {
      reposBar.classList.add("hidden");
      reposBar.innerHTML = "";
      return;
    }
    try {
      const linked = await apiFetch(`/api/chats/${encodeURIComponent(chatId)}/repositories`);
      if (!linked.length) {
        reposBar.classList.add("hidden");
        reposBar.innerHTML = "";
        return;
      }
      reposBar.classList.remove("hidden");
      reposBar.innerHTML =
        `<span class="small muted">Linked Repos:</span>` +
        linked
          .map((r) => `
            <span class="attachment-chip">
              <a href="/repositories/${encodeURIComponent(r.id)}" style="text-decoration:none;color:inherit;">📦 ${esc(r.name)}</a>
              <button type="button" class="icon-btn" data-unlink-chat-repo="${esc(r.id)}" title="Unlink repository">✕</button>
            </span>
          `)
          .join("");

      reposBar.querySelectorAll("[data-unlink-chat-repo]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await apiFetch(`/api/chats/${encodeURIComponent(chatId)}/repositories/${encodeURIComponent(btn.dataset.unlinkChatRepo)}`, {
            method: "DELETE",
          });
          await loadLinkedRepos(chatId);
        });
      });
    } catch {
      reposBar.classList.add("hidden");
    }
  }

  async function loadChatAttachments(chatId) {
    if (!chatId) {
      chatAttachments = [];
      availableClassroomFiles = { is_classroom: false, materials: [], repositories: [], independent_files: [] };
      selectedAttachmentIds.clear();
      selectedContextRefs.clear();
      renderStagedAttachments();
      closeFilesDropdown();
      return;
    }
    try {
      const avail = await apiFetch(`/api/chats/${encodeURIComponent(chatId)}/available-files`);
      availableClassroomFiles = avail || { is_classroom: false, materials: [], repositories: [], independent_files: [] };
      chatAttachments = Array.isArray(avail.chat_files) ? avail.chat_files : [];
      const validIds = new Set(chatAttachments.map((a) => a.id));
      selectedAttachmentIds = new Set([...selectedAttachmentIds].filter((id) => validIds.has(id)));
      renderStagedAttachments();
      if (filesDropdownOpen) renderFilesDropdown();
    } catch {
      chatAttachments = [];
      availableClassroomFiles = { is_classroom: false, materials: [], repositories: [], independent_files: [] };
      selectedAttachmentIds.clear();
      selectedContextRefs.clear();
      renderStagedAttachments();
    }
  }

  function updateWorkspaceOptions(workspaces) {
    const cur = currentChat ? (currentChat.workspace_id || "") : "";
    wsSelect.innerHTML = `<option value="">Unassigned</option>` +
      workspaces.map((w) => `<option value="${esc(w.id)}">${esc(w.name)}</option>`).join("");
    wsSelect.value = cur;
  }

  async function loadProvidersAndModels(providerId, selectedOverride, { forceRefresh = true } = {}) {
    if (forceRefresh || !providerList.length) {
      try {
        providerList = await apiFetch("/api/providers");
      } catch {
        providerList = [];
      }
      providerMap = new Map(providerList.map((p) => [p.provider_id, p]));
    }

    if (providerList.length) {
      providerSelect.innerHTML = `<option value="">Select Provider</option>` + providerList
        .map((p) => {
          const suffix = p.is_default ? " (default)" : (p.configured ? (p.connected ? "" : " (offline)") : " (not configured)");
          return `<option value="${esc(p.provider_id)}">${esc(p.provider_id)}${suffix}</option>`;
        })
        .join("");
    }

    let targetPid = (providerId || "").trim();
    const curMeta = targetPid ? providerMap.get(targetPid) : null;
    if (!targetPid || !curMeta || !curMeta.configured || !curMeta.connected) {
      const connectedDefault = providerList.find((p) => p.is_default && p.connected);
      const anyConnected = providerList.find((p) => p.connected);
      const anyConfigured = providerList.find((p) => p.configured);
      const fallback = connectedDefault || anyConnected || anyConfigured;
      if (fallback) {
        const hadNoProvider = !targetPid;
        targetPid = fallback.provider_id;
        if (hadNoProvider && currentChat && currentChat.id) {
          currentChat.provider_id = targetPid;
          apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ provider_id: targetPid }),
          }).catch(() => {});
        }
      } else {
        targetPid = "";
      }
    }

    providerSelect.value = targetPid;
    updateProviderStatusDot(targetPid);

    modelSelect.innerHTML = `<option value="">Auto (Smart Routing)</option>`;
    modelMap = new Map();
    if (!targetPid) {
      showInfo("No LLM provider is configured or reachable on the server. Ask an admin to configure one in Admin Settings → Models & Ping.");
      updateWebSearchBtn();
      return;
    }

    try {
      const data = await apiFetch(`/api/models?provider_id=${encodeURIComponent(targetPid)}`);
      if (data.error && (!data.connected || !(data.models || []).length)) {
        showInfo(`Provider '${targetPid}': ${data.error}`);
      } else {
        showInfo("");
      }
      (data.models || []).forEach((m) => {
        modelMap.set(m.id, m);
        const opt = document.createElement("option");
        opt.value = m.id;
        opt.textContent = m.parameter_size && m.parameter_size !== "Unknown"
          ? `${m.id} (${m.parameter_size})`
          : m.id;
        modelSelect.appendChild(opt);
      });
    } catch {
      // Provider offline or unconfigured
    }
    modelSelect.value = selectedOverride || "";
    updateWebSearchBtn();
  }

  function formatMetaLine(meta) {
    if (!meta) return "";
    const parts = [];
    if (meta.routing && meta.routing.model) parts.push(`Model: ${meta.routing.model} [${meta.routing.tier}]`);
    if (meta.tokens_per_second) parts.push(`${meta.tokens_per_second} tok/s`);
    if (meta.rag) {
      const modeName = meta.rag.learning_mode === "classroom" ? "Classroom" : "Research";
      parts.push(`Mode: ${modeName}`);
      parts.push(`RAG: ${meta.rag.retrieved_doc_chunks} doc, ${meta.rag.recalled_episodic_turns} mem`);
    }
    const toolCalls = meta.mcp && Array.isArray(meta.mcp.tool_calls) ? meta.mcp.tool_calls : [];
    if (toolCalls.length > 0) {
      parts.push(`Tools: ${toolCalls.map((t) => t.tool).join(", ")}`);
    }
    const webSources = meta.mcp && meta.mcp.web_search && Array.isArray(meta.mcp.web_search.sources)
      ? meta.mcp.web_search.sources
      : [];
    if (webSources.length > 0) {
      parts.push(`Web: ${webSources.length} source${webSources.length === 1 ? "" : "s"}`);
    }
    return parts.join(" · ");
  }

  function renderWebSourcesHtml(meta) {
    const toolCalls = meta && meta.mcp && Array.isArray(meta.mcp.tool_calls) ? meta.mcp.tool_calls : [];
    const sources = meta && meta.mcp && meta.mcp.web_search && Array.isArray(meta.mcp.web_search.sources)
      ? meta.mcp.web_search.sources
      : [];
    let html = "";
    if (toolCalls.length > 0) {
      const callItems = toolCalls
        .map((tc) => {
          const statusText = tc.ok
            ? "ok"
            : `error${tc.error ? `: ${esc(tc.error)}` : ""}`;
          return `<li><code>${esc(tc.tool)}</code>(<code>${esc(JSON.stringify(tc.arguments || {}))}</code>) -> ${statusText}</li>`;
        })
        .join("");
      html += `<details class="web-sources-box"><summary>MCP Tool Calls (${toolCalls.length})</summary><ul>${callItems}</ul></details>`;
    }
    if (sources.length > 0) {
      const items = sources
        .map((s) => {
          const rawUrl = String(s.url || "");
          const safeUrl = /^https?:\/\//i.test(rawUrl) ? rawUrl : "";
          const title = esc(s.title || rawUrl || "Source");
          const snippet = s.snippet ? `<div class="small muted">${esc(s.snippet)}</div>` : "";
          const link = safeUrl
            ? `<a href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">${title}</a>`
            : `<span>${title}</span>`;
          return `<li>${link}${snippet}</li>`;
        })
        .join("");
      html += `<details class="web-sources-box"><summary>Web Sources (${sources.length})</summary><ul>${items}</ul></details>`;
    }
    return html;
  }

  function isNearBottom(threshold = 90) {
    return messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight <= threshold;
  }

  function scrollMessagesToBottom(force = false) {
    if (force || isNearBottom()) {
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
  }

  function hideSelectionPopup() {
    if (selectionPopup) selectionPopup.classList.add("hidden");
  }

  function renderReplyContextBar() {
    if (!replyContextBar) return;
    if (!pendingReplyQuote) {
      replyContextBar.classList.add("hidden");
      replyContextBar.innerHTML = "";
      return;
    }
    const clean = pendingReplyQuote.text.replace(/\s+/g, " ").trim();
    const excerpt = clean.length > 90 ? `${clean.slice(0, 87).trimEnd()}...` : clean;
    const targetLabel = pendingReplyQuote.role === "user" ? "Replying to yourself" : "Replying to AI";
    replyContextBar.classList.remove("hidden");
    replyContextBar.innerHTML = `
      <span class="reply-context-text"><strong>${esc(targetLabel)}</strong>: “${esc(excerpt)}”</span>
      <button type="button" class="icon-btn reply-context-dismiss" id="dismiss-reply-quote-btn" title="Dismiss reply context">✕</button>
    `;
    const dismissBtn = replyContextBar.querySelector("#dismiss-reply-quote-btn");
    if (dismissBtn) {
      dismissBtn.addEventListener("click", () => {
        pendingReplyQuote = null;
        renderReplyContextBar();
      });
    }
  }

  async function copyTextToClipboard(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }

  function inspectTextSelection() {
    if (!currentChat) {
      hideSelectionPopup();
      return;
    }
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
      hideSelectionPopup();
      return;
    }
    const text = sel.toString().trim();
    if (!text) {
      hideSelectionPopup();
      return;
    }
    const anchorEl = sel.anchorNode && (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement);
    const focusEl = sel.focusNode && (sel.focusNode.nodeType === 1 ? sel.focusNode : sel.focusNode.parentElement);
    if (!anchorEl || !messagesEl.contains(anchorEl) || (focusEl && !messagesEl.contains(focusEl))) {
      hideSelectionPopup();
      return;
    }
    if (anchorEl.closest("textarea, input, button, .msg-footer-row, .inline-edit-box, .code-block-header")) {
      hideSelectionPopup();
      return;
    }
    const bubble = anchorEl.closest(".msg-bubble[data-msg-role]");
    if (!bubble) {
      hideSelectionPopup();
      return;
    }
    const rect = sel.getRangeAt(0).getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) {
      hideSelectionPopup();
      return;
    }
    lastSelectionQuote = { role: bubble.dataset.msgRole, text };
    selectionPopup.classList.remove("hidden");
    const popW = selectionPopup.offsetWidth || 130;
    const popH = selectionPopup.offsetHeight || 32;
    const centerX = rect.left + rect.width / 2 - popW / 2;
    const clampedLeft = Math.max(8, Math.min(centerX, window.innerWidth - popW - 8));
    const topPos = rect.top > popH + 14 ? rect.top - popH - 8 : rect.bottom + 8;
    selectionPopup.style.left = `${clampedLeft}px`;
    selectionPopup.style.top = `${Math.max(8, topPos)}px`;
  }

  function truncateNodesAfter(nodeEl, { removeSelf = false } = {}) {
    if (!nodeEl || nodeEl.parentElement !== messagesEl) return;
    let cur = removeSelf ? nodeEl : nodeEl.nextElementSibling;
    while (cur) {
      const next = cur.nextElementSibling;
      cur.remove();
      cur = next;
    }
  }

  function beginInlineEdit(nodeEl, msg) {
    if (isStreaming) return;
    const textEl = nodeEl.querySelector(".msg-user-text");
    if (!textEl) return;
    const originalText = msg.content || "";
    const editBox = document.createElement("div");
    editBox.className = "inline-edit-box";
    editBox.innerHTML = `
      <textarea class="inline-edit-input" rows="3"></textarea>
      <div class="inline-edit-actions">
        <button type="button" class="btn btn-primary btn-sm" data-save-edit>Save &amp; Send</button>
        <button type="button" class="btn btn-secondary btn-sm" data-cancel-edit>Cancel</button>
      </div>
    `;
    const textarea = editBox.querySelector(".inline-edit-input");
    textarea.value = originalText;
    textEl.replaceWith(editBox);
    textarea.focus();
    textarea.setSelectionRange(textarea.value.length, textarea.value.length);

    const cancelEdit = () => {
      const restored = document.createElement("div");
      restored.className = "msg-user-text";
      restored.textContent = originalText;
      editBox.replaceWith(restored);
    };

    const submitEdit = async () => {
      const nextText = textarea.value.trim();
      if (!nextText) return;
      if (nextText === originalText.trim()) {
        cancelEdit();
        truncateNodesAfter(nodeEl, { removeSelf: false });
        await sendTurn(originalText, null, null, null, {
          regenerateFromUserMessage: msg,
        });
      } else {
        truncateNodesAfter(nodeEl, { removeSelf: true });
        await sendTurn(nextText, null, null, null, {
          parentMessageId: msg.parent_message_id || "__ROOT__",
        });
      }
    };

    editBox.querySelector("[data-cancel-edit]").addEventListener("click", cancelEdit);
    editBox.querySelector("[data-save-edit]").addEventListener("click", submitEdit);
    textarea.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        cancelEdit();
      } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        submitEdit();
      }
    });
  }

  function renderMessages(messages) {
    renderedMessages = messages || [];
    renderedMap = new Map(renderedMessages.map((m) => [m.id, m]));
    hideSelectionPopup();

    if (!renderedMessages.length) {
      messagesEl.innerHTML = `<div class="muted small msg-empty-placeholder">No messages yet. Start a conversation below.</div>`;
      return;
    }

    messagesEl.innerHTML = renderedMessages
      .map((m, idx) => {
        const isUser = m.role === "user";
        const cls = isUser ? "msg-user" : "msg-assistant";
        const nodeCls = isUser ? "msg-node-user" : "msg-node-assistant";
        const thought = m.metadata && m.metadata.thought
          ? `<details class="thought-box"><summary>Thinking</summary><pre style="white-space:pre-wrap;margin:6px 0 0;">${esc(m.metadata.thought)}</pre></details>`
          : "";
        const attachedList = m.metadata && Array.isArray(m.metadata.attached_filenames) && m.metadata.attached_filenames.length
          ? m.metadata.attached_filenames
          : (m.metadata && m.metadata.attached_filename ? [m.metadata.attached_filename] : []);
        const attached = attachedList.length
          ? `<div class="msg-attached-list">${attachedList.map((fn) => `<span class="msg-attached-pill">📎 ${esc(fn)}</span>`).join("")}</div>`
          : "";
        const metaLine = !isUser ? formatMetaLine(m.metadata) : "";
        const metaHtml = metaLine ? `<div class="msg-meta">${esc(metaLine)}</div>` : "";
        const sourcesHtml = !isUser ? renderWebSourcesHtml(m.metadata) : "";
        const isLast = idx === renderedMessages.length - 1;
        const suggestions = (isLast && !isUser && m.metadata && Array.isArray(m.metadata.suggestions) && m.metadata.suggestions.length)
          ? `<div class="suggestions-row">${m.metadata.suggestions.map((q) => `<button type="button" class="suggestion-chip" data-suggest="${esc(q)}">${esc(q)}</button>`).join("")}</div>`
          : "";
        const bodyHtml = !isUser
          ? `<div class="msg-markdown">${renderMarkdownSafe(m.content)}</div>`
          : `<div class="msg-user-text">${esc(m.content)}</div>`;

        const bCount = Number(m.branch_count || 1);
        const bIdx = Number(m.branch_index || 1);
        const branchNavHtml = bCount > 1
          ? `
            <span class="branch-nav" aria-label="Branch switcher">
              ${bIdx > 1 && m.prev_sibling_id ? `<button type="button" class="branch-arrow" data-branch-target="${esc(m.prev_sibling_id)}" title="Previous branch">&lt;</button>` : ""}
              <span class="branch-counter">${bIdx}/${bCount}</span>
              ${bIdx < bCount && m.next_sibling_id ? `<button type="button" class="branch-arrow" data-branch-target="${esc(m.next_sibling_id)}" title="Next branch">&gt;</button>` : ""}
            </span>
          `
          : "";

        const actionsHtml = isUser
          ? `
            <div class="msg-actions">
              <button type="button" class="msg-action-btn" data-edit-msg="${esc(m.id)}" title="Edit &amp; branch prompt">✎ Edit</button>
              <button type="button" class="msg-action-btn" data-resend-msg="${esc(m.id)}" title="Resend &amp; regenerate reply">↻ Resend</button>
              <button type="button" class="msg-action-btn" data-copy-msg="${esc(m.id)}" title="Copy message">📋 Copy</button>
              <button type="button" class="msg-action-btn msg-action-danger" data-delete-msg="${esc(m.id)}" title="Delete message branch">🗑 Delete</button>
            </div>
          `
          : `
            <div class="msg-actions">
              <button type="button" class="msg-action-btn" data-regen-msg="${esc(m.id)}" title="Regenerate response branch">↻ Regenerate</button>
              <button type="button" class="msg-action-btn" data-copy-msg="${esc(m.id)}" title="Copy response">📋 Copy</button>
              <button type="button" class="msg-action-btn" data-fork-msg="${esc(m.id)}" title="Fork conversation up to here">⑂ Fork Chat</button>
              <button type="button" class="msg-action-btn msg-action-danger" data-delete-msg="${esc(m.id)}" title="Delete response branch">🗑 Delete</button>
            </div>
          `;

        return `
          <div class="msg-node ${nodeCls} ${isLast ? "msg-node-last" : ""}" data-node-id="${esc(m.id)}">
            <div class="msg-bubble ${cls}" data-msg-id="${esc(m.id)}" data-msg-role="${esc(m.role)}">
              <div class="msg-role">${esc(m.role)}</div>
              ${attached}
              ${thought}
              ${bodyHtml}
              ${sourcesHtml}
              ${metaHtml}
              ${suggestions}
            </div>
            <div class="msg-footer-row ${isUser ? "msg-footer-user" : "msg-footer-assistant"}">
              ${branchNavHtml}
              ${actionsHtml}
            </div>
          </div>
        `;
      })
      .join("");

    bindCodeCopyButtons(messagesEl);

    messagesEl.querySelectorAll("[data-suggest]").forEach((btn) => {
      btn.addEventListener("click", () => {
        promptInput.value = btn.dataset.suggest || "";
        promptInput.focus();
      });
    });

    messagesEl.querySelectorAll("[data-branch-target]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!currentChat || isStreaming) return;
        const targetId = btn.dataset.branchTarget;
        const res = await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/branches/select`, {
          method: "PATCH",
          body: JSON.stringify({ message_id: targetId }),
        });
        currentChat = res;
        renderMessages(res.messages || []);
      });
    });

    messagesEl.querySelectorAll("[data-copy-msg]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const msg = renderedMap.get(btn.dataset.copyMsg);
        if (!msg) return;
        await copyTextToClipboard(msg.content || "");
        const orig = btn.textContent;
        btn.textContent = "✓ Copied";
        setTimeout(() => {
          btn.textContent = orig;
        }, 1400);
      });
    });

    messagesEl.querySelectorAll("[data-edit-msg]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const msg = renderedMap.get(btn.dataset.editMsg);
        const nodeEl = btn.closest(".msg-node");
        if (msg && nodeEl) beginInlineEdit(nodeEl, msg);
      });
    });

    messagesEl.querySelectorAll("[data-resend-msg]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (isStreaming) return;
        const msg = renderedMap.get(btn.dataset.resendMsg);
        const nodeEl = btn.closest(".msg-node");
        if (!msg || !nodeEl) return;
        truncateNodesAfter(nodeEl, { removeSelf: false });
        await sendTurn(msg.content, null, null, null, {
          regenerateFromUserMessage: msg,
        });
      });
    });

    messagesEl.querySelectorAll("[data-regen-msg]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (isStreaming) return;
        const msg = renderedMap.get(btn.dataset.regenMsg);
        const nodeEl = btn.closest(".msg-node");
        if (!msg || !nodeEl) return;
        const parentUser = renderedMap.get(msg.parent_message_id);
        if (!parentUser) return;
        truncateNodesAfter(nodeEl, { removeSelf: true });
        await sendTurn(parentUser.content, null, null, null, {
          regenerateFromUserMessage: parentUser,
        });
      });
    });

    messagesEl.querySelectorAll("[data-fork-msg]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!currentChat || isStreaming) return;
        const mid = btn.dataset.forkMsg;
        const forked = await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/fork`, {
          method: "POST",
          body: JSON.stringify({ message_id: mid }),
        });
        if (onChatListMutated) await onChatListMutated();
        if (onOpenChat) {
          await onOpenChat(forked.id);
        } else {
          await openChat(forked.id);
        }
      });
    });

    messagesEl.querySelectorAll("[data-delete-msg]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!currentChat || isStreaming) return;
        const msg = renderedMap.get(btn.dataset.deleteMsg);
        if (!msg) return;
        const descCount = Number(msg.descendant_count || 0);
        if (descCount > 0) {
          const ok = await showConfirmModal({
            title: "Delete Branch Messages",
            message: `Deleting this ${msg.role === "user" ? "prompt" : "response"} will also permanently delete ${descCount} downstream message${descCount === 1 ? "" : "s"} in this branch. Continue?`,
            confirmLabel: "Delete Branch",
            danger: true,
          });
          if (!ok) return;
        }
        const res = await apiFetch(
          `/api/chats/${encodeURIComponent(currentChat.id)}/messages/${encodeURIComponent(msg.id)}`,
          { method: "DELETE" }
        );
        currentChat.messages = res.messages || [];
        renderMessages(currentChat.messages);
        if (onChatListMutated) await onChatListMutated();
      });
    });

    messagesEl.querySelectorAll(".msg-bubble[data-msg-id]").forEach((bubble) => {
      bubble.addEventListener("contextmenu", (e) => {
        const sel = window.getSelection();
        if (sel && !sel.isCollapsed) return; // preserve native copy/search on highlighted text
        if (e.target.closest("a, textarea, input, button")) return;
        const msgId = bubble.dataset.msgId;
        const msg = renderedMap.get(msgId);
        const nodeEl = bubble.closest(".msg-node");
        if (!msg || !nodeEl) return;
        const isUser = msg.role === "user";
        const items = [
          {
            label: isUser ? "Copy Message" : "Copy Response",
            icon: "📋",
            onClick: () => copyTextToClipboard(msg.content || ""),
          },
        ];
        if (isUser) {
          items.push({
            label: "Edit & Branch",
            icon: "✎",
            disabled: isStreaming,
            onClick: () => beginInlineEdit(nodeEl, msg),
          });
          items.push({
            label: "Resend & Regenerate",
            icon: "↻",
            disabled: isStreaming,
            onClick: async () => {
              truncateNodesAfter(nodeEl, { removeSelf: false });
              await sendTurn(msg.content, [], null, null, { regenerateFromUserMessage: msg });
            },
          });
        } else {
          const parentUser = renderedMap.get(msg.parent_message_id);
          if (parentUser) {
            items.push({
              label: "Regenerate Response",
              icon: "↻",
              disabled: isStreaming,
              onClick: async () => {
                truncateNodesAfter(nodeEl, { removeSelf: true });
                await sendTurn(parentUser.content, [], null, null, { regenerateFromUserMessage: parentUser });
              },
            });
          }
          items.push({
            label: "Fork Chat Here",
            icon: "⑂",
            disabled: isStreaming,
            onClick: async () => {
              const forked = await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/fork`, {
                method: "POST",
                body: JSON.stringify({ message_id: msg.id }),
              });
              if (onChatListMutated) await onChatListMutated();
              if (onOpenChat) await onOpenChat(forked.id);
              else await openChat(forked.id);
            },
          });
        }
        items.push({ separator: true });
        items.push({
          label: "Delete Branch",
          icon: "🗑",
          danger: true,
          disabled: isStreaming,
          onClick: () => {
            const delBtn = nodeEl.querySelector(`[data-delete-msg="${msg.id}"]`);
            if (delBtn) delBtn.click();
          },
        });
        showContextMenu(e, items);
      });
    });

    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function syncChatTitle(chat) {
    if (!chat || !currentChat || chat.id !== currentChat.id) return;
    currentChat.title = chat.title;
    titleEl.textContent = chat.title;
  }

  async function openChat(chatId, { showEmptyState = true } = {}) {
    if (isStreaming && activeAbortController && (!currentChat || chatId !== currentChat.id)) {
      activeAbortController.abort();
    }
    showInfo("");
    hideSelectionPopup();
    closeFilesDropdown();
    pendingReplyQuote = null;
    renderReplyContextBar();
    selectedAttachmentIds.clear();
    selectedContextRefs.clear();
    renderStagedAttachments();
    if (!chatId) {
      currentChat = null;
      container.classList.add("hidden");
      emptyState.classList.toggle("hidden", !showEmptyState);
      await Promise.all([loadChatAttachments(null), loadLinkedRepos(null)]);
      return;
    }
    const detail = await apiFetch(`/api/chats/${encodeURIComponent(chatId)}`);
    currentChat = detail;
    emptyState.classList.add("hidden");
    container.classList.remove("hidden");
    titleEl.textContent = detail.title;

    const isClassroom = detail.mode === "classroom";
    modeBadge.textContent = isClassroom ? "Classroom" : "Research";
    modeBadge.className = isClassroom ? "pill pill-classroom" : "pill pill-research";
    webSearchEnabled = !isClassroom;
    updateWebSearchBtn();

    if (isClassroom) {
      backBtn.classList.remove("hidden");
      backBtn.textContent = detail.classroom_id ? "← Classroom" : "← Classrooms";
    } else {
      backBtn.classList.add("hidden");
    }

    wsSelect.classList.toggle("hidden", Boolean(detail.classroom_id));
    wsSelect.value = detail.workspace_id || "";

    renderMessages(detail.messages || []);
    await Promise.all([
      loadChatAttachments(chatId),
      loadLinkedRepos(chatId),
      refreshMcpAvailability(detail.mode || "research"),
      loadProvidersAndModels(detail.provider_id || "", detail.model_override || "", { forceRefresh: true }),
    ]);
  }

  async function sendTurn(promptText, attachmentObjs = [], confirmLowDensity = null, existingPair = null, options = {}) {
    if (!currentChat || isStreaming) return;
    const attachmentsList = Array.isArray(attachmentObjs)
      ? attachmentObjs.filter(Boolean)
      : (attachmentObjs ? [attachmentObjs] : []);
    const {
      parentMessageId = null,
      regenerateFromUserMessage = null,
      restorePromptText = null,
      restoreReplyQuote = null,
    } = options;

    const selectedPid = (providerSelect.value || "").trim();
    const pInfo = selectedPid ? providerMap.get(selectedPid) : null;
    if (!selectedPid || (pInfo && (!pInfo.configured || !pInfo.connected))) {
      const reason = !selectedPid
        ? "No LLM provider is configured on this server."
        : (!pInfo.configured
          ? `Provider '${selectedPid}' is not configured on this server.`
          : `Provider '${selectedPid}' is currently offline (${pInfo.status_message || "unreachable"}).`);
      showInfo(
        `${reason} Select a connected provider below or ask an administrator to configure one in Admin Settings → Models & Ping.`,
        { isError: true }
      );
      return;
    }

    showInfo("");
    hideSelectionPopup();
    closeFilesDropdown();
    isStreaming = true;
    activeAbortController = new AbortController();
    sendBtn.classList.add("hidden");
    sendBtn.disabled = true;
    if (stopBtn) stopBtn.classList.remove("hidden");

    let userNode = null;
    let assistantNode = null;
    let assistantBubble = null;

    const refsSnapshot = options.contextRefs ? [...options.contextRefs] : getSelectedContextRefsList();
    if (!existingPair) {
      if (!regenerateFromUserMessage && !parentMessageId) {
        promptInput.value = "";
        selectedAttachmentIds.clear();
        selectedContextRefs.clear();
        renderStagedAttachments();
      }

      const emptyPlaceholder = messagesEl.querySelector(".msg-empty-placeholder");
      if (emptyPlaceholder) emptyPlaceholder.remove();
      messagesEl.querySelectorAll(".suggestions-row").forEach((el) => el.remove());

      if (!regenerateFromUserMessage) {
        userNode = document.createElement("div");
        userNode.className = "msg-node msg-node-user";
        const allBadges = [
          ...attachmentsList.map((a) => `<span class="msg-attached-pill">📎 ${esc(a.original_filename)}</span>`),
          ...refsSnapshot.map((r) => `<span class="msg-attached-pill">📄 ${esc(r.label)}</span>`),
        ];
        const attachedHtml = allBadges.length ? `<div class="msg-attached-list">${allBadges.join("")}</div>` : "";
        userNode.innerHTML = `
          <div class="msg-bubble msg-user" data-msg-role="user">
            <div class="msg-role">user</div>
            ${attachedHtml}
            <div class="msg-user-text">${esc(promptText)}</div>
          </div>
        `;
        messagesEl.appendChild(userNode);
      }

      assistantNode = document.createElement("div");
      assistantNode.className = "msg-node msg-node-assistant";
      assistantNode.innerHTML = `
        <div class="msg-bubble msg-assistant msg-streaming" data-msg-role="assistant">
          <div class="msg-role">assistant</div>
          <div class="stream-status-row">
            <span class="typing-dots" aria-hidden="true"><span></span><span></span><span></span></span>
            <span class="stream-status-text small muted">${regenerateFromUserMessage ? "Regenerating..." : "Thinking..."}</span>
          </div>
          <div class="stream-warning"></div>
          <details class="thought-box hidden" open>
            <summary>Thinking</summary>
            <pre class="stream-thought" style="white-space:pre-wrap;margin:6px 0 0;"></pre>
          </details>
          <div class="msg-markdown stream-content hidden"></div>
        </div>
      `;
      assistantBubble = assistantNode.querySelector(".msg-bubble");
      messagesEl.appendChild(assistantNode);
      scrollMessagesToBottom(true);
    } else {
      userNode = existingPair.userNode;
      assistantNode = existingPair.assistantNode;
      assistantBubble = assistantNode.querySelector(".msg-bubble");
      assistantBubble.classList.add("msg-streaming");
      const statusRowReset = assistantBubble.querySelector(".stream-status-row");
      const dotsReset = assistantBubble.querySelector(".typing-dots");
      const statusTextReset = assistantBubble.querySelector(".stream-status-text");
      const warningReset = assistantBubble.querySelector(".stream-warning");
      const thoughtBoxReset = assistantBubble.querySelector(".thought-box");
      const thoughtReset = assistantBubble.querySelector(".stream-thought");
      const contentReset = assistantBubble.querySelector(".stream-content");
      if (statusRowReset) statusRowReset.classList.remove("hidden");
      if (dotsReset) dotsReset.classList.remove("hidden");
      if (statusTextReset) statusTextReset.textContent = "Retrying with OCR...";
      if (warningReset) warningReset.innerHTML = "";
      if (thoughtBoxReset) thoughtBoxReset.classList.add("hidden");
      if (thoughtReset) thoughtReset.textContent = "";
      if (contentReset) {
        contentReset.classList.add("hidden");
        contentReset.innerHTML = "";
      }
      scrollMessagesToBottom(true);
    }

    const statusRow = assistantBubble.querySelector(".stream-status-row");
    const typingDotsEl = assistantBubble.querySelector(".typing-dots");
    const statusTextEl = assistantBubble.querySelector(".stream-status-text");
    const warningEl = assistantBubble.querySelector(".stream-warning");
    const thoughtBox = assistantBubble.querySelector(".thought-box");
    const thoughtEl = assistantBubble.querySelector(".stream-thought");
    const contentEl = assistantBubble.querySelector(".stream-content");

    let needsConfirmation = false;
    let hadError = false;
    let liveRawContent = "";
    const targetChatId = currentChat.id;

    try {
      await streamChatSSE(
        targetChatId,
        {
          prompt: promptText,
          attachment_id: attachmentsList.length ? attachmentsList[0].id : null,
          attachment_ids: attachmentsList.map((a) => a.id),
          selected_context_refs: refsSnapshot.map((r) => ({
            source_type: r.source_type,
            id: r.id,
            scope_id: r.source_id || "",
          })),
          provider_id: selectedPid,
          model_override: modelSelect.value || "auto",
          learning_mode: currentChat.mode || "exploration",
          confirm_low_density_ocr: confirmLowDensity,
          enable_web_search: webSearchEnabled,
          parent_message_id: parentMessageId || null,
          regenerate_from_user_message_id: regenerateFromUserMessage ? regenerateFromUserMessage.id : null,
        },
        (eventType, data) => {
          if (eventType === "status") {
            if (statusTextEl) statusTextEl.textContent = data.content || "";
            scrollMessagesToBottom(false);
          } else if (eventType === "warning") {
            const meta = data.metadata || {};
            if (meta.requires_confirmation) {
              needsConfirmation = true;
              assistantBubble.classList.remove("msg-streaming");
              if (typingDotsEl) typingDotsEl.classList.add("hidden");
              warningEl.innerHTML = `
                <div class="alert alert-warning">
                  <div>${esc(data.content)}</div>
                  <div class="row-actions" style="margin-top:8px;">
                    <button type="button" class="btn btn-primary btn-sm" id="confirm-ocr-btn">Run OCR Anyway</button>
                    <button type="button" class="btn btn-secondary btn-sm" id="cancel-ocr-btn">Cancel</button>
                  </div>
                </div>
              `;
              warningEl.querySelector("#confirm-ocr-btn").addEventListener("click", () => {
                sendTurn(promptText, attachmentsList, true, { userNode, assistantNode }, options);
              });
              warningEl.querySelector("#cancel-ocr-btn").addEventListener("click", () => {
                if (userNode) userNode.remove();
                if (assistantNode) assistantNode.remove();
                if (!regenerateFromUserMessage && !parentMessageId) {
                  promptInput.value = restorePromptText !== null ? restorePromptText : promptText;
                  selectedAttachmentIds = new Set(attachmentsList.map((a) => a.id));
                  renderStagedAttachments();
                  if (restoreReplyQuote) {
                    pendingReplyQuote = restoreReplyQuote;
                    renderReplyContextBar();
                  }
                }
                if (messagesEl.children.length === 0) {
                  renderMessages([]);
                }
              });
            } else {
              warningEl.innerHTML = `<div class="alert alert-warning">${esc(data.content)}</div>`;
            }
            scrollMessagesToBottom(false);
          } else if (eventType === "thought_delta") {
            thoughtBox.classList.remove("hidden");
            thoughtEl.textContent += data.content || "";
            scrollMessagesToBottom(false);
          } else if (eventType === "content_delta") {
            if (statusRow) statusRow.classList.add("hidden");
            contentEl.classList.remove("hidden");
            liveRawContent += data.content || "";
            contentEl.innerHTML = renderMarkdownSafe(liveRawContent);
            bindCodeCopyButtons(contentEl);
            scrollMessagesToBottom(false);
          } else if (eventType === "error") {
            hadError = true;
            assistantBubble.classList.remove("msg-streaming");
            if (typingDotsEl) typingDotsEl.classList.add("hidden");
            warningEl.innerHTML = `<div class="alert alert-error">${esc(data.content)}</div>`;
            scrollMessagesToBottom(false);
          } else if (eventType === "metadata") {
            if (statusTextEl) statusTextEl.textContent = formatMetaLine(data.metadata);
          }
        },
        { signal: activeAbortController.signal }
      );

      activeAbortController = null;
      isStreaming = false;
      if (!needsConfirmation && !hadError) {
        assistantBubble.classList.remove("msg-streaming");
        if (currentChat && currentChat.id === targetChatId) {
          await openChat(targetChatId);
        }
        if (onChatListMutated) onChatListMutated();
      }
    } catch (err) {
      activeAbortController = null;
      isStreaming = false;
      assistantBubble.classList.remove("msg-streaming");
      if (typingDotsEl) typingDotsEl.classList.add("hidden");
      if (statusRow) statusRow.classList.remove("hidden");
      if (err && err.name === "AbortError") {
        if (statusRow) {
          statusRow.innerHTML = `
            <span class="small muted">Generation stopped by user.</span>
            <button type="button" class="msg-action-btn" id="retry-stopped-btn">↻ Retry</button>
            <button type="button" class="msg-action-btn" id="discard-stopped-btn">✕ Discard</button>
          `;
          statusRow.querySelector("#retry-stopped-btn").addEventListener("click", () => {
            if (userNode) userNode.remove();
            if (assistantNode) assistantNode.remove();
            sendTurn(promptText, attachmentsList, confirmLowDensity, null, options);
          });
          statusRow.querySelector("#discard-stopped-btn").addEventListener("click", async () => {
            if (currentChat && currentChat.id === targetChatId) {
              await openChat(targetChatId);
            }
          });
        }
      } else {
        warningEl.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
      }
    } finally {
      activeAbortController = null;
      isStreaming = false;
      sendBtn.classList.remove("hidden");
      sendBtn.disabled = false;
      if (stopBtn) stopBtn.classList.add("hidden");
    }
  }

  if (stopBtn) {
    stopBtn.addEventListener("click", () => {
      if (activeAbortController) {
        activeAbortController.abort();
      }
    });
  }

  backBtn.addEventListener("click", () => {
    if (onBackFromChat) onBackFromChat(currentChat);
  });

  if (linkRepoBtn) {
    linkRepoBtn.addEventListener("click", async () => {
      if (!currentChat) return;
      const [allRepos, linked] = await Promise.all([
        apiFetch("/api/repositories"),
        apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/repositories`),
      ]);
      const linkedIds = new Set(linked.map((r) => r.id));
      const available = allRepos.filter((r) => !linkedIds.has(r.id));
      if (!available.length) {
        showInfo("No additional repositories available to link. Manage repositories on the Repositories page.");
        return;
      }
      const res = await showFormModal({
        title: "Link Repository to Chat",
        submitLabel: "Link Repository",
        fields: [
          {
            name: "repository_id",
            label: "Select Repository",
            type: "select",
            value: available[0].id,
            options: available.map((r) => ({ value: r.id, label: `${r.name} (${r.sensitivity})` })),
          },
        ],
      });
      if (!res || !res.repository_id) return;
      await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/repositories`, {
        method: "POST",
        body: JSON.stringify({ repository_id: res.repository_id }),
      });
      await loadLinkedRepos(currentChat.id);
    });
  }

  function positionFilesDropdown() {
    if (!filesDropdownEl) return;
    filesDropdownEl.style.left = "0px";
    filesDropdownEl.style.right = "auto";
    const rect = filesDropdownEl.getBoundingClientRect();
    const pad = 12;
    if (rect.right > window.innerWidth - pad) {
      const shift = rect.right - (window.innerWidth - pad);
      const minLeft = -(rect.left - pad);
      filesDropdownEl.style.left = `${Math.max(minLeft, -shift)}px`;
    }
  }

  if (attachDropdownBtn) {
    attachDropdownBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!currentChat) return;
      filesDropdownOpen = !filesDropdownOpen;
      if (filesDropdownOpen) {
        renderFilesDropdown();
        if (filesDropdownEl) {
          filesDropdownEl.classList.remove("hidden");
          positionFilesDropdown();
        }
      } else {
        if (filesDropdownEl) filesDropdownEl.classList.add("hidden");
      }
      updateAttachTriggerLabel();
    });
  }

  document.addEventListener("mousedown", (e) => {
    if (filesDropdownOpen && attachDropdownWrap && !attachDropdownWrap.contains(e.target)) {
      closeFilesDropdown();
    }
  });

  if (uploadRagBtn) {
    uploadRagBtn.addEventListener("click", () => {
      if (!currentChat) return;
      closeFilesDropdown();
      pendingUploadMode = "rag";
      fileInput.value = "";
      fileInput.click();
    });
  }

  if (webSearchBtn) {
    webSearchBtn.addEventListener("click", () => {
      webSearchEnabled = !webSearchEnabled;
      updateWebSearchBtn();
    });
  }

  fileInput.addEventListener("change", async () => {
    if (!currentChat || !fileInput.files || !fileInput.files.length) return;
    const selectedFile = fileInput.files[0];
    const formData = new FormData();
    formData.append("file", selectedFile);
    formData.append("ingest_now", pendingUploadMode === "rag" ? "true" : "false");

    showInfo(`Uploading '${selectedFile.name}'...`);
    try {
      const res = await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/attachments`, {
        method: "POST",
        body: formData,
      });
      if (pendingUploadMode === "rag") {
        const ing = res.ingestion || {};
        showInfo(
          ing.indexed
            ? `Uploaded & indexed '${res.attachment.original_filename}' (${ing.chunk_count} chunks, ${ing.total_tokens} tokens).`
            : ing.message || `Uploaded '${res.attachment.original_filename}'.`
        );
      } else {
        if (res.attachment && res.attachment.id) {
          selectedAttachmentIds.add(res.attachment.id);
        }
        showInfo(`Attached '${res.attachment.original_filename}' for your next message.`);
      }
      await loadChatAttachments(currentChat.id);
      if (typeof onFileUploadedHook === "function") {
        onFileUploadedHook(res.attachment);
      }
    } catch (err) {
      showInfo(`Upload failed: ${err.message}`, { isError: true });
    } finally {
      fileInput.value = "";
    }
  });

  composer.addEventListener("submit", async (e) => {
    e.preventDefault();
    const rawText = promptInput.value.trim();
    if (!rawText) return;
    let finalPrompt = rawText;
    const savedQuote = pendingReplyQuote;
    if (savedQuote) {
      const prefix = savedQuote.role === "user"
        ? `Earlier, the user said: (${savedQuote.text})`
        : `Earlier, you said: (${savedQuote.text})`;
      finalPrompt = `${prefix}\n\n${rawText}`;
      pendingReplyQuote = null;
      renderReplyContextBar();
    }
    const attachedNow = getSelectedAttachments();
    await sendTurn(finalPrompt, attachedNow, null, null, {
      restorePromptText: rawText,
      restoreReplyQuote: savedQuote,
    });
  });

  promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      composer.requestSubmit();
    } else if (e.key === "ArrowUp" && !promptInput.value.trim() && !isStreaming) {
      const editBtns = messagesEl.querySelectorAll(".msg-node-user [data-edit-msg]");
      if (editBtns.length) {
        e.preventDefault();
        editBtns[editBtns.length - 1].click();
      }
    }
  });

  if (renameChatBtn) {
    renameChatBtn.addEventListener("click", async () => {
      if (!currentChat) return;
      const updated = await renameChatWithDuplicatePrompt(currentChat.id, currentChat.title || "");
      if (!updated) return;
      syncChatTitle(updated);
      if (onChatListMutated) onChatListMutated();
    });
  }

  if (dupChatBtn) {
    dupChatBtn.addEventListener("click", async () => {
      if (!currentChat) return;
      const dup = await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/duplicate`, {
        method: "POST",
      });
      if (onChatListMutated) await onChatListMutated();
      if (onOpenChat) {
        await onOpenChat(dup.id);
      } else {
        await openChat(dup.id);
      }
    });
  }

  messagesEl.addEventListener("mouseup", () => setTimeout(inspectTextSelection, 0));
  messagesEl.addEventListener("keyup", () => setTimeout(inspectTextSelection, 0));
  messagesEl.addEventListener("scroll", hideSelectionPopup);

  document.addEventListener("mousedown", (e) => {
    if (!selectionPopup.contains(e.target)) {
      hideSelectionPopup();
    }
  });

  selectionPopup.addEventListener("mousedown", (e) => {
    e.preventDefault();
  });

  selectionPopup.querySelector("[data-sel-reply]").addEventListener("click", () => {
    if (!lastSelectionQuote) return;
    pendingReplyQuote = { ...lastSelectionQuote };
    renderReplyContextBar();
    const sel = window.getSelection();
    if (sel) sel.removeAllRanges();
    hideSelectionPopup();
    promptInput.focus();
  });

  selectionPopup.querySelector("[data-sel-copy]").addEventListener("click", async () => {
    if (!lastSelectionQuote) return;
    await copyTextToClipboard(lastSelectionQuote.text);
    const sel = window.getSelection();
    if (sel) sel.removeAllRanges();
    hideSelectionPopup();
  });

  wsSelect.addEventListener("change", async () => {
    if (!currentChat) return;
    const val = wsSelect.value;
    await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}`, {
      method: "PATCH",
      body: JSON.stringify(val ? { workspace_id: val } : { clear_workspace: true }),
    });
    if (onChatListMutated) onChatListMutated();
  });

  providerSelect.addEventListener("change", async () => {
    if (!currentChat) return;
    const pid = providerSelect.value;
    updateProviderStatusDot(pid);
    await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}`, {
      method: "PATCH",
      body: JSON.stringify({ provider_id: pid, clear_model_override: true }),
    });
    await loadProvidersAndModels(pid, "", { forceRefresh: true });
  });

  modelSelect.addEventListener("change", async () => {
    if (!currentChat) return;
    const mid = modelSelect.value;
    updateWebSearchBtn();
    await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}`, {
      method: "PATCH",
      body: JSON.stringify(mid ? { model_override: mid } : { clear_model_override: true }),
    });
  });

  compactBtn.addEventListener("click", async () => {
    if (!currentChat) return;
    try {
      const res = await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/compact`, { method: "POST" });
      showInfo(res.compacted ? `Compacted ${res.messages_condensed} messages (${res.original_tokens} -> ${res.new_tokens} tok).` : "Nothing to compact yet.");
    } catch (err) {
      showInfo(`Compaction error: ${err.message}`);
    }
  });

  return { openChat, setModeUI, updateWorkspaceOptions, syncChatTitle };
}
