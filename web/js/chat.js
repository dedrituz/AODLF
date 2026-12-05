import { apiFetch, streamChatSSE } from "./api.js";
import {
  bindCodeCopyButtons,
  esc,
  formatBytes,
  renameChatWithDuplicatePrompt,
  renderMarkdownSafe,
  showConfirmModal,
  showFormModal,
} from "./shell.js";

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
  const providerStatusEl = document.getElementById("chat-provider-status");
  const modelSelect = document.getElementById("chat-model-select");
  const linkRepoBtn = document.getElementById("chat-link-repo-btn");
  const ragBtn = document.getElementById("chat-rag-btn");
  const compactBtn = document.getElementById("chat-compact-btn");
  const infoStrip = document.getElementById("chat-info-strip");
  const reposBar = document.getElementById("chat-repos-bar");
  const attachmentsBar = document.getElementById("chat-attachments-bar");
  const messagesEl = document.getElementById("chat-messages");
  const composer = document.getElementById("chat-composer");
  const replyContextBar = document.getElementById("reply-context-bar");
  const fileInput = document.getElementById("chat-file-input");
  const attachBtn = document.getElementById("chat-attach-btn");
  const uploadRagBtn = document.getElementById("chat-upload-rag-btn");
  const webSearchBtn = document.getElementById("chat-web-search-btn");
  const stagedChip = document.getElementById("staged-attachment-chip");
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
  let stagedAttachment = null;
  let pendingReplyQuote = null;
  let lastSelectionQuote = null;
  let pendingUploadMode = "attach";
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

  function updateProviderStatusPill(providerId) {
    if (!providerStatusEl) return;
    if (!providerId) {
      providerStatusEl.textContent = "No Provider Connected";
      providerStatusEl.className = "pill small pill-err";
      return;
    }
    const p = providerMap.get(providerId);
    if (!p) {
      providerStatusEl.textContent = "Unknown Provider";
      providerStatusEl.className = "pill small pill-warn";
      return;
    }
    if (!p.configured) {
      providerStatusEl.textContent = "Not Configured";
      providerStatusEl.className = "pill small pill-warn";
    } else if (!p.connected) {
      providerStatusEl.textContent = "Offline";
      providerStatusEl.className = "pill small pill-err";
    } else {
      providerStatusEl.textContent = "Connected";
      providerStatusEl.className = "pill small pill-ok";
    }
  }

  function updateWebSearchBtn() {
    if (!webSearchBtn) return;
    if (!webSearchAdminAvailable) {
      webSearchBtn.disabled = true;
      webSearchBtn.textContent = "🌐 Web Search: Disabled by Admin";
      webSearchBtn.title = "Disabled for this mode in Admin MCP Tools settings.";
      webSearchBtn.classList.remove("btn-toggle-active");
      return;
    }
    webSearchBtn.disabled = false;
    const selModel = (modelSelect.value || "").trim();
    const mInfo = selModel ? modelMap.get(selModel) : null;
    const noTools = Boolean(mInfo && mInfo.capabilities && mInfo.capabilities.tools === false);
    webSearchBtn.textContent = webSearchEnabled ? "🌐 Web Search: On" : "🌐 Web Search: Off";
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

  function renderStagedChip() {
    if (!stagedAttachment) {
      stagedChip.classList.add("hidden");
      stagedChip.innerHTML = "";
      return;
    }
    stagedChip.classList.remove("hidden");
    stagedChip.innerHTML = `
      <span>Staged: <strong>${esc(stagedAttachment.original_filename)}</strong> (${esc(formatBytes(stagedAttachment.size_bytes))})</span>
      <button type="button" class="icon-btn" id="clear-staged-btn" title="Unstage attachment">✕</button>
    `;
    document.getElementById("clear-staged-btn").addEventListener("click", () => {
      stagedAttachment = null;
      renderStagedChip();
    });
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
      attachmentsBar.classList.add("hidden");
      attachmentsBar.innerHTML = "";
      return;
    }
    try {
      const items = await apiFetch(`/api/chats/${encodeURIComponent(chatId)}/attachments`);
      if (!items.length) {
        attachmentsBar.classList.add("hidden");
        attachmentsBar.innerHTML = "";
        return;
      }
      attachmentsBar.classList.remove("hidden");
      attachmentsBar.innerHTML =
        `<span class="small muted">Files:</span>` +
        items
          .map((a) => {
            const tag = a.rag_indexed
              ? `<span class="chip-tag chip-tag-rag">RAG</span>`
              : `<button type="button" class="icon-btn" data-index-att="${esc(a.id)}" title="Index into RAG">Index</button>`;
            return `
              <span class="attachment-chip">
                <span>${esc(a.original_filename)}</span>
                <span class="small muted">${esc(formatBytes(a.size_bytes))}</span>
                ${tag}
                <button type="button" class="icon-btn" data-del-att="${esc(a.id)}" title="Delete file">✕</button>
              </span>
            `;
          })
          .join("");

      attachmentsBar.querySelectorAll("[data-index-att]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const aid = btn.dataset.indexAtt;
          try {
            const res = await apiFetch(`/api/chats/${encodeURIComponent(chatId)}/rag/ingest`, {
              method: "POST",
              body: JSON.stringify({ attachment_id: aid }),
            });
            showInfo(res.indexed ? `Indexed '${res.file_name}' (${res.chunk_count} chunks, ${res.total_tokens} tokens).` : res.message);
            await loadChatAttachments(chatId);
          } catch (err) {
            showInfo(`Ingest failed: ${err.message}`);
          }
        });
      });

      attachmentsBar.querySelectorAll("[data-del-att]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const aid = btn.dataset.delAtt;
          const ok = await showConfirmModal({
            title: "Remove File",
            message: "Remove this uploaded file from the chat?",
            confirmLabel: "Remove",
            danger: true,
          });
          if (!ok) return;
          await apiFetch(`/api/chats/${encodeURIComponent(chatId)}/attachments/${encodeURIComponent(aid)}`, {
            method: "DELETE",
          });
          if (stagedAttachment && stagedAttachment.id === aid) {
            stagedAttachment = null;
            renderStagedChip();
          }
          await loadChatAttachments(chatId);
        });
      });
    } catch {
      attachmentsBar.classList.add("hidden");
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
          const tag = p.connected ? "✓" : (p.configured ? "✕" : "○");
          const suffix = p.is_default ? " (default)" : (p.configured ? (p.connected ? "" : " (offline)") : " (not configured)");
          return `<option value="${esc(p.provider_id)}">${tag} ${esc(p.provider_id)}${suffix}</option>`;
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
    updateProviderStatusPill(targetPid);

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
        const attached = m.metadata && m.metadata.attached_filename
          ? `<div class="small muted" style="margin-bottom:4px;">📎 ${esc(m.metadata.attached_filename)}</div>`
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
    pendingReplyQuote = null;
    renderReplyContextBar();
    stagedAttachment = null;
    renderStagedChip();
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

  async function sendTurn(promptText, attachmentObj, confirmLowDensity = null, existingPair = null, options = {}) {
    if (!currentChat || isStreaming) return;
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
        `${reason} Select a connected provider above or ask an administrator to configure one in Admin Settings → Models & Ping.`,
        { isError: true }
      );
      return;
    }

    showInfo("");
    hideSelectionPopup();
    isStreaming = true;
    activeAbortController = new AbortController();
    sendBtn.classList.add("hidden");
    sendBtn.disabled = true;
    if (stopBtn) stopBtn.classList.remove("hidden");

    let userNode = null;
    let assistantNode = null;
    let assistantBubble = null;

    if (!existingPair) {
      if (!regenerateFromUserMessage && !parentMessageId) {
        promptInput.value = "";
        stagedAttachment = null;
        renderStagedChip();
      }

      const emptyPlaceholder = messagesEl.querySelector(".msg-empty-placeholder");
      if (emptyPlaceholder) emptyPlaceholder.remove();
      messagesEl.querySelectorAll(".suggestions-row").forEach((el) => el.remove());

      if (!regenerateFromUserMessage) {
        userNode = document.createElement("div");
        userNode.className = "msg-node msg-node-user";
        const attachedHtml = attachmentObj
          ? `<div class="small muted" style="margin-bottom:4px;">📎 ${esc(attachmentObj.original_filename)}</div>`
          : "";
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
          attachment_id: attachmentObj ? attachmentObj.id : null,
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
                sendTurn(promptText, attachmentObj, true, { userNode, assistantNode }, options);
              });
              warningEl.querySelector("#cancel-ocr-btn").addEventListener("click", () => {
                if (userNode) userNode.remove();
                if (assistantNode) assistantNode.remove();
                if (!regenerateFromUserMessage && !parentMessageId) {
                  promptInput.value = restorePromptText !== null ? restorePromptText : promptText;
                  stagedAttachment = attachmentObj || null;
                  renderStagedChip();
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
            sendTurn(promptText, attachmentObj, confirmLowDensity, null, options);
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

  attachBtn.addEventListener("click", () => {
    if (!currentChat) return;
    pendingUploadMode = "attach";
    fileInput.value = "";
    fileInput.click();
  });

  uploadRagBtn.addEventListener("click", () => {
    if (!currentChat) return;
    pendingUploadMode = "rag";
    fileInput.value = "";
    fileInput.click();
  });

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
        stagedAttachment = res.attachment;
        renderStagedChip();
        showInfo(`Attached '${res.attachment.original_filename}' for your next message.`);
      }
      await loadChatAttachments(currentChat.id);
    } catch (err) {
      showInfo(`Upload failed: ${err.message}`);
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
    await sendTurn(finalPrompt, stagedAttachment, null, null, {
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
    updateProviderStatusPill(pid);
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

  ragBtn.addEventListener("click", async () => {
    if (!currentChat) return;
    const diag = await apiFetch(`/api/chats/${encodeURIComponent(currentChat.id)}/rag/status`);
    const docCount = diag.active_document_count ?? diag.indexed_documents ?? 0;
    const epCount = diag.episodic_turn_count ?? diag.episodic_turns ?? 0;
    showInfo(
      `Mode: ${diag.learning_mode} | Total Docs: ${docCount} (Local: ${diag.local_document_count ?? 0}, Classroom: ${diag.shared_classroom_docs ?? 0}, Repos: ${diag.shared_repository_docs ?? 0}) | ` +
      `Episodic: ${epCount} | Tokens: ${diag.working_memory_tokens}/${diag.max_context_tokens} | Embedder: ${diag.embedding_model}`
    );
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
