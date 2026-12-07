import { apiFetch, getToken, setToken } from "./api.js?v=0.4.3";
import { bindThemeToggles, createThemeToggleHtml, initTheme } from "./theme.js?v=0.4.3";

initTheme();

export function formatDisplayDate(isoStr) {
  if (!isoStr) return "—";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function renderThemeIcon(name, alt = "", cls = "ui-icon") {
  const safeName = esc(name);
  const safeAlt = esc(alt);
  const safeCls = esc(cls);
  return `<img src="/static/assets/icons/light-${safeName}.png" alt="${safeAlt}" class="${safeCls} theme-icon-light" /><img src="/static/assets/icons/dark-${safeName}.png" alt="${safeAlt}" class="${safeCls} theme-icon-dark" />`;
}

export function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

export function renderMarkdownSafe(text) {
  const raw = String(text ?? "");
  if (!raw.trim()) return "";

  const codeBlocks = [];
  const withPlaceholders = raw.replace(/```([a-zA-Z0-9_+-]*)\r?\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = codeBlocks.length;
    const label = esc((lang || "text").trim() || "text");
    const safeCode = esc(code.replace(/\r?\n$/, ""));
    codeBlocks.push(
      `<div class="code-block"><div class="code-block-header"><span>${label}</span><button type="button" class="btn btn-secondary btn-sm code-copy-btn">Copy</button></div><pre><code>${safeCode}</code></pre></div>`
    );
    return `\n@@CODE_BLOCK_${idx}@@\n`;
  });

  function formatInline(segment) {
    const inlineCodes = [];
    let s = segment.replace(/`([^`\n]+)`/g, (_, inner) => {
      const idx = inlineCodes.length;
      inlineCodes.push(`<code>${esc(inner)}</code>`);
      return `@@INLINE_CODE_${idx}@@`;
    });
    s = esc(s);
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) => {
      return `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    });
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:;]|$)/g, "$1<em>$2</em>");
    s = s.replace(/@@INLINE_CODE_(\d+)@@/g, (_, i) => inlineCodes[Number(i)] || "");
    return s;
  }

  const lines = withPlaceholders.split(/\r?\n/);
  const out = [];
  let listType = null;
  const closeList = () => {
    if (listType) {
      out.push(`</${listType}>`);
      listType = null;
    }
  };

  for (const line of lines) {
    const cbMatch = line.trim().match(/^@@CODE_BLOCK_(\d+)@@$/);
    if (cbMatch) {
      closeList();
      out.push(codeBlocks[Number(cbMatch[1])] || "");
      continue;
    }
    const hMatch = line.match(/^(#{1,3})\s+(.+)$/);
    if (hMatch) {
      closeList();
      const lvl = Math.min(4, hMatch[1].length + 1);
      out.push(`<h${lvl}>${formatInline(hMatch[2])}</h${lvl}>`);
      continue;
    }
    const ulMatch = line.match(/^\s*[-*]\s+(.+)$/);
    if (ulMatch) {
      if (listType !== "ul") {
        closeList();
        out.push("<ul>");
        listType = "ul";
      }
      out.push(`<li>${formatInline(ulMatch[1])}</li>`);
      continue;
    }
    const olMatch = line.match(/^\s*\d+\.\s+(.+)$/);
    if (olMatch) {
      if (listType !== "ol") {
        closeList();
        out.push("<ol>");
        listType = "ol";
      }
      out.push(`<li>${formatInline(olMatch[1])}</li>`);
      continue;
    }
    closeList();
    if (!line.trim()) {
      continue;
    }
    out.push(`<p>${formatInline(line)}</p>`);
  }
  closeList();
  return out.join("");
}

export function bindCodeCopyButtons(rootEl) {
  if (!rootEl) return;
  rootEl.querySelectorAll(".code-copy-btn").forEach((btn) => {
    if (btn.dataset.copyBound) return;
    btn.dataset.copyBound = "1";
    btn.addEventListener("click", async () => {
      const codeEl = btn.closest(".code-block")?.querySelector("pre code");
      if (!codeEl) return;
      try {
        await navigator.clipboard.writeText(codeEl.textContent || "");
        btn.textContent = "Copied!";
        setTimeout(() => { btn.textContent = "Copy"; }, 1200);
      } catch {
        btn.textContent = "Copy failed";
      }
    });
  });
}

export function showFormModal({ title, fields = [], submitLabel = "Save" }) {
  return new Promise((resolve) => {
    const backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";

    const fieldsHtml = fields
      .map((f) => {
        if (f.type === "select") {
          const opts = (f.options || [])
            .map((o) => `<option value="${esc(o.value)}" ${o.value === f.value ? "selected" : ""}>${esc(o.label)}</option>`)
            .join("");
          return `<label><span>${esc(f.label)}</span><select data-field="${esc(f.name)}">${opts}</select></label>`;
        }
        if (f.type === "textarea") {
          return `<label><span>${esc(f.label)}</span><textarea data-field="${esc(f.name)}" rows="${f.rows || 3}" placeholder="${esc(f.placeholder || "")}" ${f.required ? "required" : ""}>${esc(f.value || "")}</textarea></label>`;
        }
        return `<label><span>${esc(f.label)}</span><input type="${esc(f.type || "text")}" data-field="${esc(f.name)}" value="${esc(f.value || "")}" placeholder="${esc(f.placeholder || "")}" ${f.required ? "required" : ""} /></label>`;
      })
      .join("");

    backdrop.innerHTML = `
      <div class="modal-dialog" role="dialog" aria-modal="true">
        <div class="modal-header">
          <h3>${esc(title)}</h3>
          <button type="button" class="icon-btn" data-modal-cancel>✕</button>
        </div>
        <form class="stack-form" id="modal-dyn-form">
          ${fieldsHtml}
          <div class="modal-actions">
            <button type="button" class="btn btn-secondary btn-sm" data-modal-cancel>Cancel</button>
            <button type="submit" class="btn btn-primary btn-sm">${esc(submitLabel)}</button>
          </div>
        </form>
      </div>
    `;

    document.body.appendChild(backdrop);
    const firstInput = backdrop.querySelector("input, select, textarea");
    if (firstInput) firstInput.focus();

    const cleanup = (val) => {
      backdrop.remove();
      resolve(val);
    };

    backdrop.querySelectorAll("[data-modal-cancel]").forEach((btn) => {
      btn.addEventListener("click", () => cleanup(null));
    });
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) cleanup(null);
    });
    backdrop.querySelector("#modal-dyn-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const result = {};
      fields.forEach((f) => {
        const el = backdrop.querySelector(`[data-field="${f.name}"]`);
        result[f.name] = el ? el.value : "";
      });
      cleanup(result);
    });
  });
}

export function showConfirmModal({ title, message, htmlMessage = null, confirmLabel = "Confirm", danger = false }) {
  return new Promise((resolve) => {
    const backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";
    const bodyHtml = htmlMessage ? `<div class="small" style="margin:0;">${htmlMessage}</div>` : `<p class="small" style="margin:0;">${esc(message)}</p>`;
    backdrop.innerHTML = `
      <div class="modal-dialog" role="dialog" aria-modal="true">
        <div class="modal-header">
          <h3>${esc(title)}</h3>
          <button type="button" class="icon-btn" data-modal-no>✕</button>
        </div>
        ${bodyHtml}
        <div class="modal-actions">
          <button type="button" class="btn btn-secondary btn-sm" data-modal-no>Cancel</button>
          <button type="button" class="btn ${danger ? "btn-danger" : "btn-primary"} btn-sm" data-modal-yes>${esc(confirmLabel)}</button>
        </div>
      </div>
    `;
    document.body.appendChild(backdrop);

    const cleanup = (val) => {
      backdrop.remove();
      resolve(val);
    };
    backdrop.querySelectorAll("[data-modal-no]").forEach((b) => b.addEventListener("click", () => cleanup(false)));
    backdrop.querySelector("[data-modal-yes]").addEventListener("click", () => cleanup(true));
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) cleanup(false);
    });
  });
}

export function showDuplicateNameModal({ attemptedName, suggestedName }) {
  return new Promise((resolve) => {
    const backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";
    backdrop.innerHTML = `
      <div class="modal-dialog" role="dialog" aria-modal="true">
        <div class="modal-header">
          <h3>Duplicate Chat Name</h3>
          <button type="button" class="icon-btn" data-dup-cancel>✕</button>
        </div>
        <p class="small" style="margin:0 0 8px;">
          A conversation named <strong>${esc(attemptedName)}</strong> already exists.
        </p>
        <p class="small muted" style="margin:0;">
          Choose <strong>Rename</strong> to enter another name, or <strong>Continue</strong> to save it as <strong>${esc(suggestedName)}</strong>.
        </p>
        <div class="modal-actions">
          <button type="button" class="btn btn-secondary btn-sm" data-dup-cancel>Cancel</button>
          <button type="button" class="btn btn-secondary btn-sm" data-dup-rename>Rename</button>
          <button type="button" class="btn btn-primary btn-sm" data-dup-continue>Continue (${esc(suggestedName)})</button>
        </div>
      </div>
    `;
    document.body.appendChild(backdrop);

    const cleanup = (val) => {
      backdrop.remove();
      resolve(val);
    };
    backdrop.querySelectorAll("[data-dup-cancel]").forEach((b) => b.addEventListener("click", () => cleanup(null)));
    backdrop.querySelector("[data-dup-rename]").addEventListener("click", () => cleanup("rename"));
    backdrop.querySelector("[data-dup-continue]").addEventListener("click", () => cleanup("continue"));
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) cleanup(null);
    });
  });
}

export async function renameChatWithDuplicatePrompt(chatId, initialTitle) {
  let candidate = initialTitle || "";
  while (true) {
    const res = await showFormModal({
      title: "Rename Chat",
      submitLabel: "Save",
      fields: [{ name: "title", label: "Chat Title", value: candidate, required: true }],
    });
    if (!res || !res.title.trim()) return null;
    const attempted = res.title.trim();
    try {
      return await apiFetch(`/api/chats/${encodeURIComponent(chatId)}`, {
        method: "PATCH",
        body: JSON.stringify({ title: attempted }),
      });
    } catch (err) {
      const detailObj = err && err.payload && typeof err.payload.detail === "object" ? err.payload.detail : null;
      if (err && err.status === 409 && detailObj && detailObj.code === "DUPLICATE_CHAT_TITLE") {
        const choice = await showDuplicateNameModal({
          attemptedName: attempted,
          suggestedName: detailObj.suggested_title || `${attempted} (2)`,
        });
        if (choice === "rename") {
          candidate = attempted;
          continue;
        }
        if (choice === "continue") {
          return await apiFetch(`/api/chats/${encodeURIComponent(chatId)}`, {
            method: "PATCH",
            body: JSON.stringify({ title: attempted, resolve_duplicate: "auto" }),
          });
        }
      }
      return null;
    }
  }
}

let _activeContextMenu = null;

export function hideContextMenu() {
  if (_activeContextMenu) {
    _activeContextMenu.remove();
    _activeContextMenu = null;
  }
}

/**
 * Displays a custom right-click context menu at the pointer coordinates.
 * items: Array<{ label: string, icon?: string, danger?: boolean, disabled?: boolean, separator?: boolean, title?: string, onClick?: Function }>
 */
export function showContextMenu(event, items = []) {
  const validItems = (items || []).filter(Boolean);
  if (!validItems.length) return;
  event.preventDefault();
  event.stopPropagation();
  hideContextMenu();

  const menu = document.createElement("div");
  menu.className = "context-menu";
  menu.setAttribute("role", "menu");

  validItems.forEach((item) => {
    if (item.separator) {
      const sep = document.createElement("div");
      sep.className = "context-menu-sep";
      menu.appendChild(sep);
      return;
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `context-menu-item${item.danger ? " context-menu-danger" : ""}`;
    btn.setAttribute("role", "menuitem");
    if (item.disabled) btn.disabled = true;
    if (item.title) btn.title = item.title;
    btn.innerHTML = `${item.icon ? `<span class="ctx-icon">${esc(item.icon)}</span>` : ""}<span>${esc(item.label)}</span>`;
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      hideContextMenu();
      if (!item.disabled && typeof item.onClick === "function") {
        item.onClick();
      }
    });
    menu.appendChild(btn);
  });

  document.body.appendChild(menu);
  _activeContextMenu = menu;

  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const rect = menu.getBoundingClientRect();
  const left = Math.max(8, Math.min(event.clientX, vw - rect.width - 8));
  const top = Math.max(8, Math.min(event.clientY, vh - rect.height - 8));
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

if (typeof window !== "undefined") {
  window.addEventListener("mousedown", (e) => {
    if (_activeContextMenu && !_activeContextMenu.contains(e.target)) {
      hideContextMenu();
    }
  });
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hideContextMenu();
  });
  window.addEventListener("scroll", hideContextMenu, true);
  window.addEventListener("resize", hideContextMenu);
}

export function renderTopbar(activeNav, user, org, opts = {}) {
  const headerEl = document.getElementById("app-topbar");
  const bannerEl = document.getElementById("monitoring-banner");
  const isAdmin = Number(user.access_level) === 1;
  const isPending = user.status === "pending";
  const canGenerateMaterial = Boolean(opts.canGenerateMaterial);

  if (headerEl) {
    let navHtml = "";
    if (!isPending && activeNav !== "me") {
      navHtml = `
        <a href="/classroom" class="nav-link ${activeNav === "classroom" ? "active" : ""}" title="Strict RAG-grounded classrooms, notices, and study chats">Classroom</a>
        <a href="/repositories" class="nav-link ${activeNav === "repositories" ? "active" : ""}" title="Shared resource collections indexed once for classrooms and chats">Repositories</a>
        <a href="/research" class="nav-link ${activeNav === "research" ? "active" : ""}" title="Open-domain research conversations with optional web search">Research</a>
        ${canGenerateMaterial ? `<a href="/generate-material" class="nav-link ${activeNav === "generate-material" ? "active" : ""}" title="Generate assignments, quizzes, flash cards, and revision notes from classroom materials">Generate Material</a>` : ""}
        ${isAdmin ? `<a href="/admin" class="nav-link ${activeNav === "admin" ? "active" : ""}" title="Manage users, invites, providers, MCP tools, and audit logs">Admin Settings</a>` : ""}
      `;
    }

    headerEl.innerHTML = `
      <div class="topbar-left">
        <a href="/me" class="brand-lockup" style="text-decoration:none;color:inherit;" title="Go to your profile (/me)">
          ${renderThemeIcon("logo-512", "AODLF", "brand-logo-img")}
          <div class="brand-text-group">
            <span class="brand-full-name" title="Automated Open-Domain Learning Framework">Automated Open-Domain Learning Framework</span>
            <span class="brand-org-sub" title="Organization: ${esc(org.org_name)}">${esc(org.org_name)}</span>
          </div>
        </a>
        <nav class="main-nav">
          ${navHtml}
        </nav>
      </div>
      <div class="topbar-right">
        ${createThemeToggleHtml()}
        <a href="/me" class="pill topbar-user-pill ${activeNav === "me" ? "active" : ""}" title="${isPending ? "Account pending administrator approval — " : ""}View profile (${esc(user.email || "")}) — ${esc(user.role_label || `L${user.access_level}`)}">${isPending ? `<span class="status-dot status-dot-pending" aria-label="Pending approval" title="Account pending administrator approval"></span>` : ""}${esc(user.display_name)} · ${esc(user.role_label || `L${user.access_level}`)} (L${esc(user.access_level)})</a>
        <button type="button" id="logout-btn" class="btn btn-secondary btn-sm" title="End your current session and return to Sign In">Sign Out</button>
      </div>
    `;
    bindThemeToggles(headerEl);
    document.getElementById("logout-btn").addEventListener("click", async () => {
      try {
        await apiFetch("/api/auth/logout", { method: "POST" });
      } catch {
        // ignore
      }
      setToken(null);
      window.location.href = "/login";
    });
  }

  if (bannerEl) {
    const noticeText = (org.monitoring_notice || "").trim();
    const localKey = user && user.id ? `aodlf_notice_dismissed_${user.id}` : null;
    const locallyDismissed = localKey ? localStorage.getItem(localKey) === "1" : false;
    const shouldShow = Boolean(
      noticeText &&
      user.status === "active" &&
      !user.monitoring_notice_seen &&
      !locallyDismissed
    );

    if (shouldShow) {
      bannerEl.classList.remove("hidden");
      bannerEl.innerHTML = `
        <span class="monitoring-bar-text">${esc(noticeText)}</span>
        <button type="button" class="monitoring-dismiss-btn" id="dismiss-monitoring-banner-btn" aria-label="Dismiss monitoring notice" title="Dismiss notice (won't show again)">✕</button>
      `;
      const dismissBtn = document.getElementById("dismiss-monitoring-banner-btn");
      if (dismissBtn) {
        dismissBtn.addEventListener("click", async () => {
          bannerEl.classList.add("hidden");
          if (localKey) localStorage.setItem(localKey, "1");
          try {
            await apiFetch("/api/auth/me/dismiss-notice", { method: "POST" });
          } catch {
            // localStorage fallback already set
          }
        });
      }
    } else {
      bannerEl.classList.add("hidden");
      bannerEl.innerHTML = "";
    }
  }
}

export async function bootstrapAuthenticatedPage(activeNav) {
  if (!getToken()) {
    window.location.href = "/login";
    return null;
  }
  const me = await apiFetch("/api/auth/me");
  if (me.user.status === "pending" && activeNav !== "me") {
    window.location.href = "/me";
    return null;
  }
  if (activeNav === "admin" && Number(me.user.access_level) !== 1) {
    window.location.href = "/me";
    return null;
  }
  if (activeNav === "generate-material" && !me.can_generate_material) {
    window.location.href = "/classroom";
    return null;
  }
  renderTopbar(activeNav, me.user, me.org, { canGenerateMaterial: Boolean(me.can_generate_material) });
  return me;
}
