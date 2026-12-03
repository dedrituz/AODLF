import { apiFetch, streamChatSSE } from "./api.js";
import { bindCodeCopyButtons, esc, formatBytes, renderMarkdownSafe, showConfirmModal, showFormModal } from "./shell.js";

export function initChatModule({ onChatListMutated, onBackFromChat }) {
  const emptyState = document.getElementById("no-chat-selected");
  const emptyTitleEl = document.getElementById("empty-state-title");
  const emptyDescEl = document.getElementById("empty-state-desc");
  const container = document.getElementById("active-chat-container");
  const backBtn = document.getElementById("chat-back-btn");
  const titleEl = document.getElementById("active-chat-title");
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
  const streamEl = document.getElementById("chat-stream-area");
  const composer = document.getElementById("chat-composer");
  const fileInput = document.getElementById("chat-file-input");
  const attachBtn = document.getElementById("chat-attach-btn");
  const uploadRagBtn = document.getElementById("chat-upload-rag-btn");
  const webSearchBtn = document.getElementById("chat-web-search-btn");
  const stagedChip = document.getElementById("staged-attachment-chip");
  const promptInput = document.getElementById("chat-prompt-input");
  const stopBtn = document.getElementById("chat-stop-btn");
  const sendBtn = document.getElementById("chat-send-btn");

  let currentChat = null;
  let isStreaming = false;
  let activeAbortController = null;
  let providerList = [];
  let providerMap = new Map();
  let stagedAttachment = null;
  let pendingUploadMode = "attach";
  let webSearchEnabled = false;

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
    webSearchBtn.textContent = webSearchEnabled ? "🌐 Web Search: On" : "🌐 Web Search: Off";
    webSearchBtn.classList.toggle("btn-toggle-active", webSearchEnabled);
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

  function showInfo(msg) {
    if (!msg) {
      infoStrip.classList.add("hidden");
      infoStrip.textContent = "";
    } else {
      infoStrip.textContent = msg;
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
    if (!targetPid) {
      showInfo("No LLM provider is configured or reachable on the server. Ask an admin to configure one in Admin Settings → Models & Ping.");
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
    const webSources = meta.mcp && meta.mcp.web_search && Array.isArray(meta.mcp.web_search.sources)
      ? meta.mcp.web_search.sources
      : [];
    if (webSources.length > 0) {
      parts.push(`Web: ${webSources.length} source${webSources.length === 1 ? "" : "s"}`);
    }
    return parts.join(" · ");
  }

  function renderWebSourcesHtml(meta) {
    const sources = meta && meta.mcp && meta.mcp.web_search && Array.isArray(meta.mcp.web_search.sources)
      ? meta.mcp.web_search.sources
      : [];
    if (!sources.length) return "";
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
    return `<details class="web-sources-box"><summary>Web Sources (${sources.length})</summary><ul>${items}</ul></details>`;
  }

  function renderMessages(messages) {
    if (!messages || messages.length === 0) {
      messagesEl.innerHTML = `<div class="muted small">No messages yet. Start a conversation below.</div>`;
      return;
    }
    messagesEl.innerHTML = messages
      .map((m, idx) => {
        const cls = m.role === "user" ? "msg-user" : "msg-assistant";
        const thought = m.metadata && m.metadata.thought
          ? `<details class="thought-box"><summary>Thinking</summary><pre style="white-space:pre-wrap;margin:6px 0 0;">${esc(m.metadata.thought)}</pre></details>`
          : "";
        const attached = m.metadata && m.metadata.attached_filename
          ? `<div class="small muted" style="margin-bottom:4px;">📎 ${esc(m.metadata.attached_filename)}</div>`
          : "";
        const metaLine = m.role === "assistant" ? formatMetaLine(m.metadata) : "";
        const metaHtml = metaLine ? `<div class="msg-meta">${esc(metaLine)}</div>` : "";
        const sourcesHtml = m.role === "assistant" ? renderWebSourcesHtml(m.metadata) : "";
        const isLast = idx === messages.length - 1;
        const suggestions = (isLast && m.role === "assistant" && m.metadata && Array.isArray(m.metadata.suggestions) && m.metadata.suggestions.length)
          ? `<div class="suggestions-row">${m.metadata.suggestions.map((q) => `<button type="button" class="suggestion-chip" data-suggest="${esc(q)}">${esc(q)}</button>`).join("")}</div>`
          : "";
        const bodyHtml = m.role === "assistant"
          ? `<div class="msg-markdown">${renderMarkdownSafe(m.content)}</div>`
          : `<div>${esc(m.content)}</div>`;
        return `
          <div class="msg-bubble ${cls}">
            <div class="msg-role">${esc(m.role)}</div>
            ${attached}
            ${thought}
            ${bodyHtml}
            ${sourcesHtml}
            ${metaHtml}
            ${suggestions}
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
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  async function openChat(chatId, { showEmptyState = true } = {}) {
    showInfo("");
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
      loadProvidersAndModels(detail.provider_id || "", detail.model_override || "", { forceRefresh: true }),
    ]);
  }

  async function sendTurn(promptText, attachmentId, confirmLowDensity = null) {
    if (!currentChat || isStreaming) return;

    const selectedPid = (providerSelect.value || "").trim();
    const pInfo = selectedPid ? providerMap.get(selectedPid) : null;
    if (!selectedPid || (pInfo && (!pInfo.configured || !pInfo.connected))) {
      streamEl.classList.remove("hidden");
      const reason = !selectedPid
        ? "No LLM provider is configured on this server."
        : (!pInfo.configured
          ? `Provider '${selectedPid}' is not configured on this server.`
          : `Provider '${selectedPid}' is currently offline (${pInfo.status_message || "unreachable"}).`);
      streamEl.innerHTML = `<div class="alert alert-error">${esc(reason)} Select a connected provider above or ask an administrator to configure one in Admin Settings → Models & Ping.</div>`;
      return;
    }

    isStreaming = true;
    activeAbortController = new AbortController();
    sendBtn.classList.add("hidden");
    sendBtn.disabled = true;
    if (stopBtn) stopBtn.classList.remove("hidden");

    streamEl.classList.remove("hidden");
    streamEl.innerHTML = `
      <div id="live-status" class="small muted">Starting turn...</div>
      <div id="live-warning"></div>
      <details id="live-thought-box" class="thought-box hidden" open>
        <summary>Thinking</summary>
        <pre id="live-thought" style="white-space:pre-wrap;margin:6px 0 0;"></pre>
      </details>
      <div id="live-content" class="msg-bubble msg-assistant msg-markdown hidden"></div>
    `;

    const statusEl = document.getElementById("live-status");
    const warningEl = document.getElementById("live-warning");
    const thoughtBox = document.getElementById("live-thought-box");
    const thoughtEl = document.getElementById("live-thought");
    const contentEl = document.getElementById("live-content");

    let needsConfirmation = false;
    let liveRawContent = "";

    try {
      await streamChatSSE(
        currentChat.id,
        {
          prompt: promptText,
          attachment_id: attachmentId || null,
          provider_id: selectedPid,
          model_override: modelSelect.value || "auto",
          learning_mode: currentChat.mode || "exploration",
          confirm_low_density_ocr: confirmLowDensity,
          enable_web_search: webSearchEnabled,
        },
        (eventType, data) => {
          if (eventType === "status") {
            statusEl.textContent = data.content || "";
          } else if (eventType === "warning") {
            const meta = data.metadata || {};
            if (meta.requires_confirmation) {
              needsConfirmation = true;
              warningEl.innerHTML = `
                <div class="alert alert-warning">
                  <div>${esc(data.content)}</div>
                  <div class="row-actions" style="margin-top:8px;">
                    <button type="button" class="btn btn-primary btn-sm" id="confirm-ocr-btn">Run OCR Anyway</button>
                    <button type="button" class="btn btn-secondary btn-sm" id="cancel-ocr-btn">Cancel</button>
                  </div>
                </div>
              `;
              document.getElementById("confirm-ocr-btn").addEventListener("click", () => {
                sendTurn(promptText, attachmentId, true);
              });
              document.getElementById("cancel-ocr-btn").addEventListener("click", () => {
                streamEl.classList.add("hidden");
                streamEl.innerHTML = "";
              });
            } else {
              warningEl.innerHTML = `<div class="alert alert-warning">${esc(data.content)}</div>`;
            }
          } else if (eventType === "thought_delta") {
            thoughtBox.classList.remove("hidden");
            thoughtEl.textContent += data.content || "";
          } else if (eventType === "content_delta") {
            contentEl.classList.remove("hidden");
            liveRawContent += data.content || "";
            contentEl.innerHTML = renderMarkdownSafe(liveRawContent);
            bindCodeCopyButtons(contentEl);
            streamEl.scrollTop = streamEl.scrollHeight;
          } else if (eventType === "error") {
            warningEl.innerHTML = `<div class="alert alert-error">${esc(data.content)}</div>`;
          } else if (eventType === "metadata") {
            statusEl.textContent = formatMetaLine(data.metadata);
          }
        },
        { signal: activeAbortController.signal }
      );

      if (!needsConfirmation) {
        stagedAttachment = null;
        renderStagedChip();
        promptInput.value = "";
        streamEl.classList.add("hidden");
        streamEl.innerHTML = "";
        await openChat(currentChat.id);
        if (onChatListMutated) onChatListMutated();
      }
    } catch (err) {
      if (err && err.name === "AbortError") {
        statusEl.textContent = "Generation stopped by user.";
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
    const text = promptInput.value.trim();
    if (!text) return;
    await sendTurn(text, stagedAttachment ? stagedAttachment.id : null, null);
  });

  promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      composer.requestSubmit();
    }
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

  return { openChat, setModeUI, updateWorkspaceOptions };
}
