import { useCallback, useEffect, useState } from 'react';
import { Sidebar } from './components/Sidebar';
import { RightPanel } from './components/RightPanel';
import { TaskTabsBar } from './components/TaskTabsBar';
import { WorkbenchPage } from './pages/WorkbenchPage';
import { TasksPage } from './pages/TasksPage';
import { TaskDetailPage } from './pages/TaskDetailPage';
import { HumanReviewPage } from './pages/HumanReviewPage';
import { ResumesPage } from './pages/ResumesPage';
import { ProfilePage } from './pages/ProfilePage';
import { MemoriesPage } from './pages/MemoriesPage';
import { CompaniesJobsPage } from './pages/CompaniesJobsPage';
import { ApplicationsPage } from './pages/ApplicationsPage';
import { ApplicationListsPage } from './pages/ApplicationListsPage';
import { SettingsPage } from './pages/SettingsPage';
import { ChatPage } from './pages/ChatPage';
import { CareerPage } from './pages/CareerPage';
import { JobDiscoveryPage } from './pages/JobDiscoveryPage';
import { isBridgeAvailable } from './api/bridge';
import { FocusTaskContext } from './state/focusTask';
import { useAppRoute, type AppRoute } from './state/route';

const STORAGE_FOCUS = 'applyagent.focusTaskId';
const STORAGE_RIGHT_COLLAPSED = 'applyagent.rightCollapsed';

function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string | null): void {
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch {
    // storage unavailable: keep in-memory state only
  }
}

function BridgeUnavailable() {
  return (
    <div className="ag-bridge-fallback">
      <div className="ag-bridge-card">
        <h1>ApplyAgent 需要桌面应用环境</h1>
        <p>
          为保证本地会话令牌不暴露给网页，渲染层不直接访问本地服务，所有业务能力通过 Electron
          主进程代理桥提供。请在项目根目录使用以下命令启动完整桌面应用：
        </p>
        <code>npm --prefix apps/desktop run desktop</code>
        <p>
          如需本地模拟招聘站演示，可使用：
          <br />
          <code style={{ marginTop: 8 }}>npm --prefix apps/desktop run desktop:demo</code>
        </p>
      </div>
    </div>
  );
}

function renderPage(route: AppRoute) {
  switch (route.page) {
    case 'workbench':
      return <WorkbenchPage />;
    case 'chat':
      return <ChatPage />;
    case 'career':
      return <CareerPage />;
    case 'discovery':
      return <JobDiscoveryPage />;
    case 'tasks':
      return route.taskId ? <TaskDetailPage taskId={route.taskId} /> : <TasksPage />;
    case 'lists':
      return <ApplicationListsPage />;
    case 'human':
      return <HumanReviewPage />;
    case 'resumes':
      return <ResumesPage />;
    case 'profile':
      return <ProfilePage />;
    case 'memories':
      return <MemoriesPage />;
    case 'companies':
      return <CompaniesJobsPage />;
    case 'applications':
      return <ApplicationsPage />;
    case 'settings':
      return <SettingsPage />;
    default:
      return <WorkbenchPage />;
  }
}

function DesktopApp() {
  const route = useAppRoute();
  const [collapsed, setCollapsed] = useState(() => readStorage(STORAGE_RIGHT_COLLAPSED) === '1');
  const [focusTaskId, setFocusTaskIdState] = useState<string | null>(() =>
    readStorage(STORAGE_FOCUS),
  );

  const setFocusTaskId = useCallback((taskId: string | null) => {
    setFocusTaskIdState(taskId);
    writeStorage(STORAGE_FOCUS, taskId);
  }, []);

  useEffect(() => {
    if (route.taskId) setFocusTaskId(route.taskId);
  }, [route.taskId, setFocusTaskId]);

  useEffect(() => {
    writeStorage(STORAGE_RIGHT_COLLAPSED, collapsed ? '1' : '0');
  }, [collapsed]);

  return (
    <FocusTaskContext.Provider value={{ focusTaskId, setFocusTaskId }}>
      <div className={`ag-shell${collapsed ? ' right-collapsed' : ''}`}>
        <Sidebar />
        <main className="ag-center">
          <TaskTabsBar />
          <div className="ag-center-scroll" key={`${route.page}:${route.taskId ?? ''}`}>
            {renderPage(route)}
          </div>
        </main>
        <RightPanel collapsed={collapsed} onToggle={() => setCollapsed((v) => !v)} />
      </div>
    </FocusTaskContext.Provider>
  );
}

export default function App() {
  if (!isBridgeAvailable()) return <BridgeUnavailable />;
  return <DesktopApp />;
}
