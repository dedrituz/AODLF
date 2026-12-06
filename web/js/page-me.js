import { apiFetch, setToken } from "./api.js";
import { bootstrapAuthenticatedPage, esc, formatDisplayDate } from "./shell.js";

function showFeedback(message, tone = "info") {
  const bannerEl = document.getElementById("me-status-banner");
  if (!bannerEl) return;
  const clsMap = {
    success: "alert-success",
    error: "alert-error",
    warning: "alert-warning",
    info: "alert-info",
  };
  bannerEl.className = `alert ${clsMap[tone] || "alert-info"}`;
  bannerEl.style.maxWidth = "720px";
  bannerEl.style.margin = "16px auto 0";
  bannerEl.innerHTML = `<span class="small">${esc(message)}</span>`;
}

function renderProfile(me) {
  const user = me.user;
  const org = me.org;
  const isPending = user.status === "pending";

  document.getElementById("me-display-name").textContent = user.display_name || "—";
  document.getElementById("me-email").textContent = user.email || "—";
  document.getElementById("me-role").textContent = `${user.role_label || `L${user.access_level}`} (Level ${user.access_level})`;
  document.getElementById("me-org-name").textContent = org.org_name || "—";
  document.getElementById("me-user-id").textContent = user.id || "—";
  document.getElementById("me-created-at").textContent = formatDisplayDate(user.created_at);

  const statusPill = document.getElementById("me-status-pill");
  statusPill.textContent = (user.status || "unknown").toUpperCase();
  statusPill.className = `pill ${isPending ? "pill-warn" : "pill-ok"}`;

  const bannerEl = document.getElementById("me-status-banner");
  const actionsEl = document.getElementById("me-actions");

  if (isPending) {
    bannerEl.className = "alert alert-warning";
    bannerEl.style.maxWidth = "720px";
    bannerEl.style.margin = "16px auto 0";
    bannerEl.innerHTML = `
      <strong>Account Pending Approval</strong>
      <p class="small" style="margin:6px 0 0;">
        Your account (<code>${esc(user.email)}</code>) is currently awaiting activation by an administrator.
        Classrooms, Repositories, and Research tools remain locked until your account is approved.
      </p>
    `;

    actionsEl.innerHTML = `
      <button type="button" id="me-refresh-btn" class="btn btn-primary">Refresh Status</button>
      <button type="button" id="me-signout-btn" class="btn btn-secondary">Sign Out</button>
    `;

    document.getElementById("me-refresh-btn").addEventListener("click", async () => {
      try {
        const latest = await apiFetch("/api/auth/me");
        if (latest.user.status === "active") {
          showFeedback("Account approved! Redirecting to Classroom...", "success");
          window.location.href = "/classroom";
          return;
        }
        renderProfile(latest);
        showFeedback("Account is still pending administrator approval.", "warning");
      } catch (err) {
        showFeedback(err.message || "Failed to refresh account status.", "error");
      }
    });

    document.getElementById("me-signout-btn").addEventListener("click", async () => {
      try {
        await apiFetch("/api/auth/logout", { method: "POST" });
      } catch {
        // ignore
      }
      setToken(null);
      window.location.href = "/login";
    });
  } else {
    bannerEl.className = "alert alert-info";
    bannerEl.style.maxWidth = "720px";
    bannerEl.style.margin = "16px auto 0";
    bannerEl.innerHTML = `
      <strong>Account Active</strong>
      <p class="small" style="margin:6px 0 0;">
        Your account is active and has full access to your assigned AODLF workspaces.
      </p>
    `;

    actionsEl.innerHTML = `
      <a href="/classroom" class="btn btn-primary">Open Classroom</a>
      <a href="/repositories" class="btn btn-secondary">Repositories</a>
      <a href="/research" class="btn btn-secondary">Research</a>
      ${Number(user.access_level) === 1 ? `<a href="/admin" class="btn btn-secondary">Admin Settings</a>` : ""}
    `;
  }
}

async function init() {
  const me = await bootstrapAuthenticatedPage("me");
  if (!me) return;
  renderProfile(me);
}

init();
