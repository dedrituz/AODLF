import { apiFetch, clearSuspendedDetail, getToken, readSuspendedDetail, setToken } from "./api.js?v=0.4.3";
import { formatDisplayDate } from "./shell.js?v=0.4.3";
import { initTheme, mountFloatingThemeToggle } from "./theme.js?v=0.4.3";

initTheme();
mountFloatingThemeToggle();

const cardEl = document.getElementById("suspended-card");
const backLink = document.getElementById("suspended-back-login");

if (backLink) {
  backLink.addEventListener("click", () => {
    clearSuspendedDetail();
  });
}

function revealSuspended(detail) {
  if (detail) {
    document.getElementById("suspended-message").textContent =
      detail.detail || "Your account has been suspended by an administrator.";
    document.getElementById("suspended-reason").textContent =
      detail.reason || "Suspended by an administrator.";
    document.getElementById("suspended-at").textContent =
      formatDisplayDate(detail.suspended_at);
  }
  if (cardEl) cardEl.classList.remove("hidden");
}

async function validateSuspendedAccess() {
  const token = getToken();
  if (token) {
    try {
      const me = await apiFetch("/api/auth/me");
      if (me && me.user && me.user.status !== "suspended") {
        clearSuspendedDetail();
        window.location.replace("/me");
        return;
      }
    } catch (err) {
      const detailObj = err && err.payload && typeof err.payload.detail === "object" ? err.payload.detail : null;
      if (err && err.status === 403 && detailObj && detailObj.code === "ACCOUNT_SUSPENDED") {
        revealSuspended(detailObj);
        return;
      }
      setToken(null);
      clearSuspendedDetail();
      window.location.replace("/login");
      return;
    }
  }

  const detail = readSuspendedDetail();
  if (!detail || detail.code !== "ACCOUNT_SUSPENDED") {
    window.location.replace("/login");
    return;
  }
  revealSuspended(detail);
}

validateSuspendedAccess();
