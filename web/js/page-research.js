import { bootstrapAuthenticatedPage } from "./shell.js?v=0.4.3";
import { initWorkspaceModule } from "./workspace.js?v=0.4.3";
import { initChatModule } from "./chat.js?v=0.4.3";

function pushUrl(url) {
  if (window.location.pathname !== url) {
    window.history.pushState({}, "", url);
  }
}

async function main() {
  const me = await bootstrapAuthenticatedPage("research");
  if (!me) return;

  let workspaceModule = null;
  let chatModule = null;

  async function openChatInPane(chatId, { push = true } = {}) {
    if (!chatId) {
      if (push) pushUrl("/research");
      workspaceModule.setActiveSelection({ chatId: null, classroomId: null });
      await chatModule.openChat(null, { showEmptyState: true });
      return;
    }
    if (push) pushUrl(`/research/${encodeURIComponent(chatId)}`);
    workspaceModule.setActiveSelection({ chatId, classroomId: null });
    await chatModule.openChat(chatId, { showEmptyState: true });
  }

  async function syncFromLocation() {
    const parts = window.location.pathname.split("/").filter(Boolean);
    if (parts[0] === "research" && parts[1]) {
      try {
        await openChatInPane(decodeURIComponent(parts[1]), { push: false });
        return;
      } catch {
        // fallback
      }
    }
    await openChatInPane(null, { push: false });
  }

  chatModule = initChatModule({
    onChatListMutated: () => workspaceModule.refresh(),
    onBackFromChat: () => openChatInPane(null, { push: true }),
    onOpenChat: (chatId) => openChatInPane(chatId, { push: true }),
  });

  workspaceModule = initWorkspaceModule({
    onSelectChat: (chatId) => openChatInPane(chatId, { push: true }),
    onWorkspacesUpdated: (wsList) => chatModule.updateWorkspaceOptions(wsList),
    onChatRenamed: (chat) => chatModule.syncChatTitle(chat),
  });

  workspaceModule.setMode("exploration");
  chatModule.setModeUI("exploration");
  await workspaceModule.refresh();

  const emptyNewBtn = document.getElementById("empty-new-chat-btn");
  if (emptyNewBtn) {
    emptyNewBtn.addEventListener("click", () => workspaceModule.createChat());
  }

  window.addEventListener("popstate", () => {
    syncFromLocation();
  });

  await syncFromLocation();
}

main();
