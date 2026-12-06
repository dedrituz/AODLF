import { readSuspendedDetail } from "./api.js";
import { formatDisplayDate } from "./shell.js";
import { initTheme, mountFloatingThemeToggle } from "./theme.js";

initTheme();
mountFloatingThemeToggle();

const detail = readSuspendedDetail();
if (detail) {
  document.getElementById("suspended-message").textContent =
    detail.detail || "Your account has been suspended by an administrator.";
  document.getElementById("suspended-reason").textContent =
    detail.reason || "Suspended by an administrator.";
  document.getElementById("suspended-at").textContent =
    formatDisplayDate(detail.suspended_at);
}
