import { bootstrapAuthenticatedPage } from "./shell.js";
import { initWorkspaceModule } from "./workspace.js";
import { initChatModule } from "./chat.js";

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

  async function openChatInPane(chatId) {
    if (!chatId) {
      pushUrl("/research");
      workspaceModule.setActiveSelection({ chatId: null, classroomId: null });
      await chatModule.openChat(null, { showEmptyState: true });
      return;
    }
    pushUrl(`/research/${encodeURIComponent(chatId)}`);
    workspaceModule.setActiveSelection({ chatId, classroomId: null });
    await chatModule.openChat(chatId, { showEmptyState: true });
  }

  chatModule = initChatModule({
    onChatListMutated: () => workspaceModule.refresh(),
    onBackFromChat: () => openChatInPane(null),
    onOpenChat: (chatId) => openChatInPane(chatId),
  });

  workspaceModule = initWorkspaceModule({
    onSelectChat: (chatId) => openChatInPane(chatId),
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

  const parts = window.location.pathname.split("/").filter(Boolean);
  if (parts[0] === "research" && parts[1]) {
    try {
      await openChatInPane(parts[1]);
      return;
    } catch {
      // fallback
    }
  }

  await openChatInPane(null);
}

main();
