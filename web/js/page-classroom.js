import { bootstrapAuthenticatedPage } from "./shell.js?v=0.4.3";
import { initWorkspaceModule } from "./workspace.js?v=0.4.3";
import { initChatModule } from "./chat.js?v=0.4.3";
import { initClassroomModule } from "./classroom.js?v=0.4.3";

function pushUrl(url, { replace = false } = {}) {
  if (window.location.pathname !== url) {
    if (replace) {
      window.history.replaceState({}, "", url);
    } else {
      window.history.pushState({}, "", url);
    }
  }
}

async function main() {
  const me = await bootstrapAuthenticatedPage("classroom");
  if (!me) return;

  let workspaceModule = null;
  let chatModule = null;
  let classroomModule = null;
  let suppressUrlPush = false;

  async function showClassroomsHome({ push = true } = {}) {
    if (push && !suppressUrlPush) pushUrl("/classroom");
    workspaceModule.setActiveSelection({ chatId: null, classroomId: null });
    await chatModule.openChat(null, { showEmptyState: false });
    classroomModule.renderHome(workspaceModule.getClassrooms(), workspaceModule.getWorkspaces(), { push: false });
  }

  async function openClassroomDetail(classroomId, { push = true } = {}) {
    if (!classroomId) {
      await showClassroomsHome({ push });
      return;
    }
    if (push && !suppressUrlPush) pushUrl(`/classroom/${encodeURIComponent(classroomId)}`);
    workspaceModule.setActiveSelection({ chatId: null, classroomId });
    await chatModule.openChat(null, { showEmptyState: false });
    await classroomModule.openClassroom(classroomId, workspaceModule.getWorkspaces(), { push: false });
  }

  async function openChatInPane(chatId, { push = true } = {}) {
    classroomModule.hideViews();
    if (!chatId) {
      await showClassroomsHome({ push });
      return;
    }
    if (push && !suppressUrlPush) pushUrl(`/classroom/chat/${encodeURIComponent(chatId)}`);
    workspaceModule.setActiveSelection({ chatId, classroomId: null });
    await chatModule.openChat(chatId, { showEmptyState: true });
  }

  async function syncFromLocation() {
    suppressUrlPush = true;
    try {
      const parts = window.location.pathname.split("/").filter(Boolean);
      if (parts[0] === "classroom" && parts[1] === "chat" && parts[2]) {
        try {
          await openChatInPane(decodeURIComponent(parts[2]), { push: false });
          return;
        } catch {
          // fall through to home
        }
      } else if (parts[0] === "classroom" && parts[1]) {
        try {
          await openClassroomDetail(decodeURIComponent(parts[1]), { push: false });
          return;
        } catch {
          // fall through to home
        }
      }
      await showClassroomsHome({ push: false });
    } finally {
      suppressUrlPush = false;
    }
  }

  classroomModule = initClassroomModule({
    onOpenChat: (chatId) => openChatInPane(chatId, { push: true }),
    onClassroomsChanged: () => workspaceModule.refresh(),
    onUrlChange: (url) => {
      if (!suppressUrlPush) pushUrl(url);
    },
  });

  chatModule = initChatModule({
    onChatListMutated: () => workspaceModule.refresh(),
    onBackFromChat: async (chat) => {
      if (chat && chat.classroom_id) {
        await openClassroomDetail(chat.classroom_id, { push: true });
      } else {
        await showClassroomsHome({ push: true });
      }
    },
    onOpenChat: (chatId) => openChatInPane(chatId, { push: true }),
  });

  workspaceModule = initWorkspaceModule({
    onSelectChat: (chatId) => openChatInPane(chatId, { push: true }),
    onSelectClassroom: (classroomId) => openClassroomDetail(classroomId, { push: true }),
    onCreateClassroomClick: (workspaces) => classroomModule.promptCreateClassroom(workspaces),
    onWorkspacesUpdated: (wsList) => chatModule.updateWorkspaceOptions(wsList),
    onChatRenamed: (chat) => chatModule.syncChatTitle(chat),
  });

  workspaceModule.setMode("classroom");
  chatModule.setModeUI("classroom");
  await workspaceModule.refresh();

  window.addEventListener("popstate", () => {
    syncFromLocation();
  });

  await syncFromLocation();
}

main();
