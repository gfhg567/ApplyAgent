import {
  AppstoreOutlined,
  FolderOpenOutlined,
  RocketOutlined,
  SearchOutlined,
  SettingOutlined,
} from '@ant-design/icons';
import type { ReactNode } from 'react';
import type { PageKey } from '../state/route';
import { useAppRoute, navigate } from '../state/route';
import { useEnvironment, useHealth, useTasksOverview } from '../api/hooks';

interface NavHubItem {
  key: PageKey;
  label: string;
  icon: ReactNode;
  matchPages: PageKey[];
  badge?: 'attention';
}

const PRIMARY_NAV: NavHubItem[] = [
  {
    key: 'workbench',
    label: '工作台',
    icon: <AppstoreOutlined />,
    matchPages: ['workbench', 'chat'],
  },
  {
    key: 'discovery',
    label: '找工作',
    icon: <SearchOutlined />,
    matchPages: ['discovery', 'import-jobs', 'companies'],
  },
  {
    key: 'tasks',
    label: '投递中心',
    icon: <RocketOutlined />,
    matchPages: ['tasks', 'lists', 'human', 'applications'],
    badge: 'attention',
  },
  {
    key: 'resumes',
    label: '我的资料',
    icon: <FolderOpenOutlined />,
    matchPages: ['resumes', 'profile', 'memories'],
  },
];

export function Sidebar() {
  const route = useAppRoute();
  const health = useHealth();
  const env = useEnvironment();
  const tasks = useTasksOverview();

  const pendingCount = (tasks.data?.items ?? []).filter((t) =>
    ['waiting_human', 'review', 'verifying'].includes(t.state),
  ).length;

  const healthDot = health.isError ? 'err' : health.data ? 'ok' : 'busy';
  const healthText = health.isError
    ? '本地服务未连接'
    : health.data
      ? health.data.worker_running
        ? '本地服务已连接 · 自动执行服务运行中'
        : '本地服务已连接 · 自动执行服务未运行'
      : '正在检查本地服务…';

  return (
    <aside className="ag-sidebar">
      <div className="ag-brand">
        <span className="ag-brand-mark">A</span>
        <span className="ag-brand-name">ApplyAgent</span>
      </div>

      <nav className="ag-nav ag-nav-compact" aria-label="主导航">
        {PRIMARY_NAV.map((item) => {
          const active = item.matchPages.includes(route.page);
          const badge =
            item.badge === 'attention' && pendingCount > 0 ? pendingCount : null;
          return (
            <button
              key={item.key}
              type="button"
              className={`ag-nav-item ag-nav-item-primary${active ? ' active' : ''}`}
              onClick={() => navigate(item.key)}
              data-nav={item.key}
            >
              {item.icon}
              <span>{item.label}</span>
              {badge !== null ? (
                <span className="ag-nav-badge alert" title="待人工 / 待审核 / 待核验任务">
                  {badge}
                </span>
              ) : null}
            </button>
          );
        })}
      </nav>

      <div className="ag-sidebar-settings-wrap">
        <button
          type="button"
          className={`ag-nav-item ag-nav-item-primary${route.page === 'settings' ? ' active' : ''}`}
          onClick={() => navigate('settings')}
          data-nav="settings"
        >
          <SettingOutlined />
          <span>设置</span>
        </button>
      </div>

      <div className="ag-sidebar-footer">
        <div className="ag-runtime-line" data-testid="runtime-status">
          <span className={`ag-dot ${healthDot}`} />
          <span>{healthText}</span>
        </div>
        {env.data?.realSitePilot ? (
          <span className="ag-demo-badge">真实站点模式 · 浏览器窗口可见</span>
        ) : env.data?.mode === 'local-mock' ? (
          <span className="ag-demo-badge">
            {env.data.visibleBrowser ? '本地演示 · 浏览器窗口可见' : '本地演示模式'}
          </span>
        ) : null}
        <div className="ag-privacy-note">本地优先 · 数据仅保存在本机 · 页面不直接访问网络</div>
      </div>
    </aside>
  );
}
