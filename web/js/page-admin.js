import { bootstrapAuthenticatedPage } from "./shell.js";
import { initAdminModule } from "./admin.js";

async function main() {
  const me = await bootstrapAuthenticatedPage("admin");
  if (!me) return;
  const admin = initAdminModule();
  await admin.refresh();
}

main();
