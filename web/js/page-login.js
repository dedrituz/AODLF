import { apiFetch, getToken, saveSuspendedDetail, setToken } from "./api.js";
import { initTheme, mountFloatingThemeToggle } from "./theme.js";

initTheme();
mountFloatingThemeToggle();

const loginForm = document.getElementById("login-form");
const registerForm = document.getElementById("register-form");
const authError = document.getElementById("auth-error");
const inviteBanner = document.getElementById("invite-banner");
const tabBtns = document.querySelectorAll("[data-auth-tab]");
const tabRegBtn = document.getElementById("tab-register-btn");
const regEmail = document.getElementById("reg-email");
const regInviteToken = document.getElementById("reg-invite-token");

function showError(msg) {
  if (!msg) {
    authError.classList.add("hidden");
    authError.textContent = "";
  } else {
    authError.textContent = msg;
    authError.classList.remove("hidden");
  }
}

function switchAuthTab(tabName) {
  showError("");
  tabBtns.forEach((b) => b.classList.toggle("active", b.dataset.authTab === tabName));
  loginForm.classList.toggle("hidden", tabName !== "login");
  registerForm.classList.toggle("hidden", tabName !== "register");
  const subtitle = document.querySelector(".brand-header p.muted");
  if (subtitle) {
    subtitle.textContent =
      tabName === "register"
        ? "Create an account to join Classrooms, Repositories, and Research."
        : "Sign in to access Classrooms, Repositories, and Research.";
  }
}

tabBtns.forEach((btn) => {
  btn.addEventListener("click", () => switchAuthTab(btn.dataset.authTab));
});

loginForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  showError("");
  const email = document.getElementById("login-email").value.trim();
  const password = document.getElementById("login-password").value;
  try {
    const res = await apiFetch("/api/auth/login", {
      method: "POST",
      skipAuth: true,
      body: JSON.stringify({ email, password }),
    });
    setToken(res.access_token);
    window.location.href = res.user && res.user.status === "pending" ? "/me" : "/classroom";
  } catch (err) {
    const detailObj = err.payload && typeof err.payload.detail === "object" ? err.payload.detail : null;
    if (err.status === 403 && detailObj && detailObj.code === "ACCOUNT_SUSPENDED") {
      saveSuspendedDetail(detailObj);
      window.location.href = "/suspended";
      return;
    }
    showError(err.message);
  }
});

registerForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  showError("");
  const email = regEmail.value.trim();
  const display_name = document.getElementById("reg-name").value.trim();
  const password = document.getElementById("reg-password").value;
  const invite_token = regInviteToken.value.trim() || null;
  try {
    const res = await apiFetch("/api/auth/register", {
      method: "POST",
      skipAuth: true,
      body: JSON.stringify({ email, display_name, password, invite_token }),
    });
    setToken(res.access_token);
    window.location.href = res.user && res.user.status === "pending" ? "/me" : "/classroom";
  } catch (err) {
    showError(err.message);
  }
});

async function bootstrap() {
  try {
    const org = await apiFetch("/api/org/public", { skipAuth: true });
    document.getElementById("auth-org-name").textContent = org.org_name;
    document.getElementById("auth-notice-box").textContent = org.monitoring_notice;
    if (!org.allow_self_signup && !window.location.search.includes("invite=")) {
      tabRegBtn.classList.add("hidden");
    }
  } catch {
    // ignore
  }

  const params = new URLSearchParams(window.location.search);
  const inviteToken = params.get("invite");
  if (inviteToken) {
    switchAuthTab("register");
    regInviteToken.value = inviteToken;
    try {
      const info = await apiFetch(`/api/auth/invite/${encodeURIComponent(inviteToken)}`, { skipAuth: true });
      if (info.valid) {
        regEmail.value = info.email;
        regEmail.readOnly = true;
        inviteBanner.textContent = `Invite valid for ${info.email} — Role: ${info.target_role_label}`;
        inviteBanner.classList.remove("hidden");
        tabRegBtn.classList.remove("hidden");
      } else {
        showError(`This invite link is ${info.status}.`);
      }
    } catch (err) {
      showError(err.message);
    }
    return;
  }

  if (getToken()) {
    try {
      const me = await apiFetch("/api/auth/me");
      window.location.href = me.user && me.user.status === "pending" ? "/me" : "/classroom";
    } catch {
      // handled by api.js
    }
  }
}

bootstrap();
