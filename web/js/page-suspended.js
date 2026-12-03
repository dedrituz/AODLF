import { readSuspendedDetail } from "./api.js";

const detail = readSuspendedDetail();
if (detail) {
  document.getElementById("suspended-message").textContent =
    detail.detail || "Your account has been suspended by an administrator.";
  document.getElementById("suspended-reason").textContent =
    detail.reason || "Suspended by an administrator.";
  document.getElementById("suspended-at").textContent =
    detail.suspended_at || "—";
}
