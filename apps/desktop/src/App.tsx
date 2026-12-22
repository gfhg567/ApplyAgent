import { useCallback, useEffect, useState } from 'react';
import {
  AppstoreOutlined,
  AuditOutlined,
  BankOutlined,
  BulbOutlined,
  FileExcelOutlined,
  FileTextOutlined,
  IdcardOutlined,
  MessageOutlined,
  OrderedListOutlined,
  ProjectOutlined,
  RobotOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import { Sidebar } from './components/Sidebar';
import { RightPanel } from './components/RightPanel';
import { TaskTabsBar } from './components/TaskTabsBar';
import { HubTabsBar, type HubTabItem } from './components/HubTabsBar';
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
import { JobDiscoveryPage } from './pages/JobDiscoveryPage';
import { JobSheetImportPage } from './pages/JobSheetImportPage';
import { getBridge, isBridgeAvailable } from './api/bridge';
import { useTasksOverview } from './api/hooks';
import { FocusTaskContext } from './state/focusTask';
import { navigate, useAppRoute, type AppRoute } from './state/route';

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

function hubTabsFor(route: AppRoute, pendingCount: number): HubTabItem[] | null {
  if (route.page === 'tasks' && route.taskId) return null;
  if (route.page === 'workbench' || route.page === 'chat') {
    return [
      { key: 'workbench', label: '总览', icon: <AppstoreOutlined /> },
      { key: 'chat', label: 'AI 助手', icon: <RobotOutlined /> },
    ];
  }
  if (route.page === 'discovery' || route.page === 'import-jobs' || route.page === 'companies') {
    return [
      { key: 'discovery', label: '全网搜岗', icon: <SearchOutlined /> },
      { key: 'import-jobs', label: '飞书 / 表格导入', icon: <FileExcelOutlined /> },
      { key: 'companies', label: '企业与岗位库', icon: <BankOutlined /> },
    ];
  }
  if (
    route.page === 'tasks' ||
    route.page === 'lists' ||
    route.page === 'human' ||
    route.page === 'applications'
  ) {
    return [
      { key: 'tasks', label: '投递任务', icon: <ProjectOutlined /> },
      { key: 'lists', label: '批量清单', icon: <OrderedListOutlined /> },
      { key: 'human', label: '待我处理', icon: <MessageOutlined />, badge: pendingCount },
      { key: 'applications', label: '已投递记录', icon: <AuditOutlined /> },
    ];
  }
  if (route.page === 'resumes' || route.page === 'profile' || route.page === 'memories') {
    return [
      { key: 'resumes', label: '我的简历', icon: <FileTextOutlined /> },
      { key: 'profile', label: '个人档案', icon: <IdcardOutlined /> },
      { key: 'memories', label: 'AI 记忆', icon: <BulbOutlined /> },
    ];
  }
  return null;
}

function renderPage(route: AppRoute) {
  switch (route.page) {
    case 'workbench':
      return <WorkbenchPage />;
    case 'chat':
      return <ChatPage />;
    case 'discovery':
      return <JobDiscoveryPage />;
    case 'import-jobs':
      return <JobSheetImportPage />;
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
  const tasks = useTasksOverview();
  const pendingCount = (tasks.data?.items ?? []).filter((t) =>
    ['waiting_human', 'review', 'verifying'].includes(t.state),
  ).length;
  const hubTabs = hubTabsFor(route, pendingCount);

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

  useEffect(() => {
    const sub = getBridge().onNotificationSelectTask;
    if (typeof sub !== 'function') return undefined;
    return sub((taskId) => {
      setFocusTaskId(taskId);
      setCollapsed(false);
      navigate(`tasks/${taskId}`);
    });
  }, [setFocusTaskId]);

  return (
    <FocusTaskContext.Provider value={{ focusTaskId, setFocusTaskId }}>
      <div className={`ag-shell${collapsed ? ' right-collapsed' : ''}`}>
        <Sidebar />
        <main className="ag-center">
          <TaskTabsBar />
          {hubTabs ? <HubTabsBar activeKey={route.page} items={hubTabs} /> : null}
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
