import { bootstrapAuthenticatedPage } from "./shell.js?v=0.4.3";
import { initRepositoriesModule } from "./repositories.js?v=0.4.3";

async function main() {
  const me = await bootstrapAuthenticatedPage("repositories");
  if (!me) return;

  let suppressUrlPush = false;

  const reposModule = initRepositoriesModule({
    onUrlChange: (url) => {
      if (!suppressUrlPush && window.location.pathname !== url) {
        window.history.pushState({}, "", url);
      }
    },
  });

  async function syncFromLocation() {
    suppressUrlPush = true;
    try {
      const parts = window.location.pathname.split("/").filter(Boolean);
      if (parts.length >= 2 && parts[0] === "repositories") {
        try {
          await reposModule.openRepository(decodeURIComponent(parts[1]));
          return;
        } catch {
          // fallback to home
        }
      }
      await reposModule.renderHome();
    } finally {
      suppressUrlPush = false;
    }
  }

  window.addEventListener("popstate", () => {
    syncFromLocation();
  });

  await syncFromLocation();
}

main();
