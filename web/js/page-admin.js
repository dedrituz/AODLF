import { bootstrapAuthenticatedPage } from "./shell.js?v=0.4.3";
import { initAdminModule } from "./admin.js?v=0.4.3";

async function main() {
  const me = await bootstrapAuthenticatedPage("admin");
  if (!me) return;
  const admin = initAdminModule();
  await admin.refresh();
}

main();
