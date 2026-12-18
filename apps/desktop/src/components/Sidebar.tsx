import {
  AppstoreOutlined,
  AuditOutlined,
  BankOutlined,
  BulbOutlined,
  CompassOutlined,
  FileTextOutlined,
  IdcardOutlined,
  MessageOutlined,
  OrderedListOutlined,
  ProjectOutlined,
  RobotOutlined,
  SearchOutlined,
  SettingOutlined,
} from '@ant-design/icons';
import type { ReactNode } from 'react';
import type { PageKey } from '../state/route';
import { useAppRoute, navigate } from '../state/route';
import { useEnvironment, useHealth, useTasksOverview } from '../api/hooks';

interface NavItem {
  key: PageKey;
  label: string;
  icon: ReactNode;
  badge?: 'attention';
}

const NAV_GROUPS: Array<{ label: string; items: NavItem[] }> = [
  {
    label: '总览',
    items: [
      { key: 'workbench', label: '求职工作台', icon: <AppstoreOutlined /> },
      { key: 'chat', label: 'AI 助手', icon: <RobotOutlined /> },
      { key: 'career', label: '求职规划', icon: <CompassOutlined /> },
    ],
  },
  {
    label: '求职执行',
    items: [
      { key: 'tasks', label: '投递任务中心', icon: <ProjectOutlined /> },
      { key: 'lists', label: '投递清单', icon: <OrderedListOutlined /> },
      { key: 'human', label: '人工介入与审核', icon: <MessageOutlined />, badge: 'attention' },
      { key: 'resumes', label: '我的简历', icon: <FileTextOutlined /> },
      { key: 'profile', label: '个人档案', icon: <IdcardOutlined /> },
      { key: 'memories', label: 'AI 记忆', icon: <BulbOutlined /> },
    ],
  },
  {
    label: '发现与记录',
    items: [
      { key: 'discovery', label: '找工作', icon: <SearchOutlined /> },
      { key: 'companies', label: '企业岗位', icon: <BankOutlined /> },
      { key: 'applications', label: '投递记录', icon: <AuditOutlined /> },
    ],
  },
  {
    label: '设置',
    items: [{ key: 'settings', label: '模型设置', icon: <SettingOutlined /> }],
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

      <nav className="ag-nav" aria-label="主导航">
        {NAV_GROUPS.map((group) => (
          <div className="ag-nav-group" key={group.label}>
            <div className="ag-nav-label">{group.label}</div>
            {group.items.map((item) => {
              const active = route.page === item.key;
              const badge =
                item.badge === 'attention' && pendingCount > 0 ? pendingCount : null;
              return (
                <button
                  key={item.key}
                  type="button"
                  className={`ag-nav-item${active ? ' active' : ''}`}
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
          </div>
        ))}
      </nav>

      <div className="ag-sidebar-footer">
        <div className="ag-runtime-line" data-testid="runtime-status">
          <span className={`ag-dot ${healthDot}`} />
          <span>{healthText}</span>
        </div>
        {env.data?.realSitePilot ? (
          <span className="ag-demo-badge">真实站点试验 · 浏览器窗口可见</span>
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
