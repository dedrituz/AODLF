import { bootstrapAuthenticatedPage } from "./shell.js";
import { initRepositoriesModule } from "./repositories.js";

async function main() {
  const me = await bootstrapAuthenticatedPage("repositories");
  if (!me) return;

  const reposModule = initRepositoriesModule({
    onUrlChange: (url) => {
      if (window.location.pathname !== url) {
        window.history.pushState({}, "", url);
      }
    },
  });

  const parts = window.location.pathname.split("/").filter(Boolean);
  if (parts.length >= 2 && parts[0] === "repositories") {
    try {
      await reposModule.openRepository(parts[1]);
      return;
    } catch {
      // fallback to home
    }
  }
  await reposModule.renderHome();
}

main();
