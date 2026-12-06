const THEME_STORAGE_KEY = "aodlf_theme";

const SUN_ICON = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>`;
const MOON_ICON = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>`;

export function getPreferredTheme() {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === "light" || saved === "dark") return saved;
  } catch {
    // ignore storage errors
  }
  if (typeof window !== "undefined" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
    return "dark";
  }
  return "light";
}

function updateToggleButtons(theme) {
  const isDark = theme === "dark";
  document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
    btn.setAttribute("aria-pressed", isDark ? "true" : "false");
    btn.setAttribute("title", isDark ? "Switch to Light Mode" : "Switch to Dark Mode");
    btn.innerHTML = isDark
      ? `${SUN_ICON}<span>Light</span>`
      : `${MOON_ICON}<span>Dark</span>`;
  });
}

export function applyTheme(theme) {
  const resolved = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", resolved);
  updateToggleButtons(resolved);
  return resolved;
}

export function toggleTheme() {
  const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
  const next = current === "dark" ? "light" : "dark";
  try {
    localStorage.setItem(THEME_STORAGE_KEY, next);
  } catch {
    // ignore storage errors
  }
  return applyTheme(next);
}

export function initTheme() {
  return applyTheme(getPreferredTheme());
}

export function createThemeToggleHtml(extraClass = "") {
  const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
  const isDark = current === "dark";
  return `<button type="button" class="btn btn-secondary btn-sm theme-toggle-btn ${extraClass}" data-theme-toggle aria-label="Toggle color theme" aria-pressed="${isDark ? "true" : "false"}" title="${isDark ? "Switch to Light Mode" : "Switch to Dark Mode"}">${isDark ? `${SUN_ICON}<span>Light</span>` : `${MOON_ICON}<span>Dark</span>`}</button>`;
}

export function bindThemeToggles(root = document) {
  root.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
    if (btn.dataset.themeBound === "1") return;
    btn.dataset.themeBound = "1";
    btn.addEventListener("click", () => toggleTheme());
  });
}

export function mountFloatingThemeToggle() {
  if (document.querySelector(".floating-theme-toggle")) {
    updateToggleButtons(getPreferredTheme());
    return;
  }
  const wrapper = document.createElement("div");
  wrapper.className = "floating-theme-toggle";
  wrapper.innerHTML = createThemeToggleHtml();
  document.body.appendChild(wrapper);
  bindThemeToggles(wrapper);
}
