import { bootstrapAuthenticatedPage } from "./shell.js";
import { initWorkspaceModule } from "./workspace.js";
import { initChatModule } from "./chat.js";
import { initClassroomModule } from "./classroom.js";

function pushUrl(url) {
  if (window.location.pathname !== url) {
    window.history.pushState({}, "", url);
  }
}

async function main() {
  const me = await bootstrapAuthenticatedPage("classroom");
  if (!me) return;

  let workspaceModule = null;
  let chatModule = null;
  let classroomModule = null;

  async function showClassroomsHome() {
    pushUrl("/classroom");
    workspaceModule.setActiveSelection({ chatId: null, classroomId: null });
    await chatModule.openChat(null, { showEmptyState: false });
    classroomModule.renderHome(workspaceModule.getClassrooms(), workspaceModule.getWorkspaces());
  }

  async function openClassroomDetail(classroomId) {
    if (!classroomId) {
      await showClassroomsHome();
      return;
    }
    workspaceModule.setActiveSelection({ chatId: null, classroomId });
    await chatModule.openChat(null, { showEmptyState: false });
    await classroomModule.openClassroom(classroomId, workspaceModule.getWorkspaces());
  }

  async function openChatInPane(chatId) {
    classroomModule.hideViews();
    if (!chatId) {
      await showClassroomsHome();
      return;
    }
    pushUrl(`/classroom/chat/${encodeURIComponent(chatId)}`);
    workspaceModule.setActiveSelection({ chatId, classroomId: null });
    await chatModule.openChat(chatId, { showEmptyState: true });
  }

  classroomModule = initClassroomModule({
    onOpenChat: (chatId) => openChatInPane(chatId),
    onClassroomsChanged: () => workspaceModule.refresh(),
    onUrlChange: (url) => pushUrl(url),
  });

  chatModule = initChatModule({
    onChatListMutated: () => workspaceModule.refresh(),
    onBackFromChat: async (chat) => {
      if (chat && chat.classroom_id) {
        await openClassroomDetail(chat.classroom_id);
      } else {
        await showClassroomsHome();
      }
    },
    onOpenChat: (chatId) => openChatInPane(chatId),
  });

  workspaceModule = initWorkspaceModule({
    onSelectChat: (chatId) => openChatInPane(chatId),
    onSelectClassroom: (classroomId) => openClassroomDetail(classroomId),
    onCreateClassroomClick: (workspaces) => classroomModule.promptCreateClassroom(workspaces),
    onWorkspacesUpdated: (wsList) => chatModule.updateWorkspaceOptions(wsList),
    onChatRenamed: (chat) => chatModule.syncChatTitle(chat),
  });

  workspaceModule.setMode("classroom");
  chatModule.setModeUI("classroom");
  await workspaceModule.refresh();

  const parts = window.location.pathname.split("/").filter(Boolean);
  if (parts[0] === "classroom" && parts[1] === "chat" && parts[2]) {
    try {
      await openChatInPane(parts[2]);
      return;
    } catch {
      // fall through to home
    }
  } else if (parts[0] === "classroom" && parts[1]) {
    try {
      await openClassroomDetail(parts[1]);
      return;
    } catch {
      // fall through to home
    }
  }
  await showClassroomsHome();
}

main();
