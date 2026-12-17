import { Button, Spin, Tag } from 'antd';
import {
  ArrowRightOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  PlusOutlined,
} from '@ant-design/icons';
import { useFocusTask } from '../state/focusTask';
import { navigate } from '../state/route';
import {
  jobHeadline,
  useEnvironment,
  useHealth,
  useJobsMap,
  useTask,
  useTaskRequests,
  useTaskStreamAutoRefresh,
  useTasksOverview,
} from '../api/hooks';
import { StateTag } from './StateTag';
import { StreamStatusPill } from './StreamStatusPill';
import { TaskEventTimeline } from './TaskEventTimeline';
import { formatRelative, REMEMBER_SCOPE_LABELS, taskAttentionReason } from '../utils/format';
import { fieldLabel } from '../utils/display';

export function RightPanel({
  collapsed,
  onToggle,
}: {
  collapsed: boolean;
  onToggle: () => void;
}) {
  const { focusTaskId, setFocusTaskId } = useFocusTask();
  const health = useHealth();
  const env = useEnvironment();
  const overview = useTasksOverview();
  const jobsMap = useJobsMap();
  const taskQuery = useTask(focusTaskId);
  const pendingRequests = useTaskRequests(focusTaskId, 'pending');
  const stream = useTaskStreamAutoRefresh(focusTaskId);

  if (collapsed) {
    return (
      <aside className="ag-right-rail" aria-label="任务协作面板（已收起）">
        <Button
          type="text"
          size="small"
          icon={<MenuUnfoldOutlined />}
          onClick={onToggle}
          aria-label="展开任务协作面板"
          title="展开任务协作面板"
        />
        <span
          className={`ag-dot ${health.isError ? 'err' : health.data ? 'ok' : 'busy'}`}
          title={health.isError ? '本地服务未连接' : '本地服务已连接'}
        />
      </aside>
    );
  }

  const task = taskQuery.data;
  const job = task ? jobsMap.get(task.job_ref) : undefined;
  const headline = task ? jobHeadline(job, task.job_ref) : null;
  const recentTasks = (overview.data?.items ?? []).slice(0, 4);
  const pendingList = pendingRequests.data?.items ?? [];
  const recentEvents = stream.events.slice(-7);

  return (
    <aside className="ag-right" aria-label="任务协作面板">
      <div className="ag-right-head">
        <div className="ag-right-head-main">
          <h2 className="ag-right-title">任务协作</h2>
          <div className="ag-right-subtitle">自动执行状态 · 人工协作与执行记录</div>
        </div>
        <Button
          type="text"
          size="small"
          icon={<MenuFoldOutlined />}
          onClick={onToggle}
          aria-label="收起任务协作面板"
          title="收起任务协作面板"
        />
      </div>

      <div className="ag-right-body">
        {!focusTaskId ? (
          <>
            <section>
              <h3 className="ag-right-section-title">运行环境</h3>
              <div className="ag-right-card">
                <div className="ag-kv">
                  <span className="k">本地服务</span>
                  <span className="v">
                    {health.isError ? '未连接' : health.data ? '已连接' : '检查中…'}
                  </span>
                </div>
                <div className="ag-kv">
                  <span className="k">执行服务</span>
                  <span className="v">
                    {health.data ? (health.data.worker_running ? '运行中' : '未运行') : '—'}
                  </span>
                </div>
                <div className="ag-kv">
                  <span className="k">并发执行</span>
                  <span className="v">
                    {health.data?.max_concurrent_tasks
                      ? `${health.data.active_task_count ?? 0}/${health.data.max_concurrent_tasks}${
                          health.data.pending_task_count
                            ? ` · 排队 ${health.data.pending_task_count}`
                            : ''
                        }`
                      : '—'}
                  </span>
                </div>
                <div className="ag-kv">
                  <span className="k">运行模式</span>
                  <span className="v">
                    {env.data?.mode === 'local-mock' ? '本地演示' : '标准本地模式'}
                  </span>
                </div>
                {env.data?.mockAtsBaseUrl ? (
                  <div className="ag-kv">
                    <span className="k">模拟站点</span>
                    <span className="v ag-mono">{env.data.mockAtsBaseUrl}</span>
                  </div>
                ) : null}
              </div>
              <p className="ag-right-hint">
                所有数据都保存在本机；登录信息由应用在后台安全保存，页面不会直接暴露。
              </p>
            </section>

            <section>
              <h3 className="ag-right-section-title">协作面板</h3>
              <p className="ag-right-tip">
                打开或创建一个投递任务后，这里会持续显示 <strong>执行进度</strong>、
                <strong>待你处理的请求</strong>与审核状态提示。
              </p>
              <div style={{ marginTop: 10, display: 'flex', gap: 8 }}>
                <Button
                  size="small"
                  icon={<PlusOutlined />}
                  onClick={() => {
                    navigate('tasks');
                  }}
                >
                  前往任务中心
                </Button>
              </div>
            </section>

            {recentTasks.length > 0 ? (
              <section>
                <h3 className="ag-right-section-title">最近任务</h3>
                <div className="ag-list" style={{ border: '1px solid var(--ag-border)', borderRadius: 8 }}>
                  {recentTasks.map((item) => {
                    const itemJob = jobsMap.get(item.job_ref);
                    const itemHeadline = jobHeadline(itemJob, item.job_ref);
                    return (
                      <button
                        key={item.task_id}
                        type="button"
                        className="ag-list-row"
                        onClick={() => {
                          setFocusTaskId(item.task_id);
                          navigate(`tasks/${item.task_id}`);
                        }}
                      >
                        <div className="ag-list-main">
                          <div className="ag-list-title">{itemHeadline.title}</div>
                          <div className="ag-list-sub">
                            {itemHeadline.company} · {formatRelative(item.updated_at)}
                          </div>
                        </div>
                        <StateTag state={item.state} />
                      </button>
                    );
                  })}
                </div>
              </section>
            ) : null}
          </>
        ) : taskQuery.isLoading && !task ? (
          <div style={{ padding: '24px 0', textAlign: 'center' }}>
            <Spin size="small" />
          </div>
        ) : !task ? (
          <section>
            <h3 className="ag-right-section-title">当前任务</h3>
            <p className="ag-right-tip">无法读取当前关注的任务，可能任务不存在或后端已重启。</p>
            <Button size="small" style={{ marginTop: 8 }} onClick={() => navigate('tasks')}>
              前往任务中心
            </Button>
          </section>
        ) : (
          <>
            <section>
              <h3 className="ag-right-section-title">当前任务</h3>
              <div className="ag-right-card">
                <div className="ag-right-task-title">{headline?.title}</div>
                <div className="ag-right-task-company">{headline?.company}</div>
                <div className="ag-right-task-meta">
                  <StateTag state={task.state} />
                  <span className="ag-mono ag-muted">rev {task.revision}</span>
                  <span className="ag-mono ag-muted">{task.task_id}</span>
                </div>
                {task.control_request ? (
                  <div className="ag-right-hint">
                    控制请求：{task.control_request === 'pause' ? '等待安全边界暂停' : '等待安全边界取消'}
                  </div>
                ) : null}
                <div style={{ marginTop: 10 }}>
                  <Button
                    size="small"
                    type="link"
                    style={{ paddingInline: 0 }}
                    icon={<ArrowRightOutlined />}
                    iconPosition="end"
                    onClick={() => {
                      setFocusTaskId(task.task_id);
                      navigate(`tasks/${task.task_id}`);
                    }}
                  >
                    打开任务详情
                  </Button>
                </div>
              </div>
            </section>

            <section>
              <h3 className="ag-right-section-title">协作提示</h3>
              <p className="ag-right-tip">
                {task.state === 'waiting_human' ? (
                  <>
                    <strong>等待你补充信息</strong>：任务已在人工介入点暂停，待处理{' '}
                    {pendingList.length || task.pending_request_count} 项。补充完成后任务才会继续执行。
                  </>
                ) : task.state === 'review' ? (
                  <>
                    <strong>待审核确认</strong>：表单已准备好，请核对提交前的确认清单并选择是否授权提交。
                    未确认前不会提交；审核后任何变更都会使旧确认失效。
                  </>
                ) : task.state === 'verifying' ? (
                  <>
                    <strong>提交结果待核验</strong>：系统不会自动重复提交，可在任务详情触发只读核验以确认结果。
                  </>
                ) : task.state === 'failed' ? (
                  <>
                    <strong>任务执行失败</strong>
                    {task.error_code ? `（${task.error_code}）` : ''}
                    ：查看事件时间线定位原因；仅在不存在提交意图或结果未知记录时才允许重试。
                  </>
                ) : task.state === 'paused' ? (
                  <>
                    <strong>任务已暂停</strong>：可在任务详情继续执行或取消任务。
                  </>
                ) : task.state === 'succeeded' ? (
                  <>
                    <strong>任务已完成</strong>：提交结果已核验成功，可在投递记录中查看凭证。
                  </>
                ) : task.state === 'cancelled' ? (
                  <>
                    <strong>任务已取消</strong>：历史事件与记录仍会保留。
                  </>
                ) : (
                  <>
                    <strong>任务正在自动执行</strong>：系统会自动查看页面、填写信息并核对填写结果，
                    下方会实时同步进度。
                  </>
                )}
              </p>
              {taskAttentionReason(task.state) ? (
                <p className="ag-right-hint">
                  当前待处理原因：{taskAttentionReason(task.state)}
                </p>
              ) : null}
            </section>

            {pendingList.length > 0 ? (
              <section>
                <h3 className="ag-right-section-title">待处理请求</h3>
                <div className="ag-right-card" style={{ padding: '4px 12px' }}>
                  {pendingList.map((req) => (
                    <div className="ag-request-row" key={req.request_id}>
                      <div style={{ minWidth: 0, flex: 1 }}>
                        <div className="ag-request-title">{req.field_label || fieldLabel(req.field_key)}</div>
                        <div className="ag-request-meta">
                          {req.field_label || fieldLabel(req.field_key)}
                          {req.remember_scope
                            ? ` · ${REMEMBER_SCOPE_LABELS[req.remember_scope] ?? req.remember_scope}`
                            : ''}
                        </div>
                      </div>
                      <Tag bordered={false} color={req.required ? 'warning' : undefined}>
                        {req.required ? '必填' : '选填'}
                      </Tag>
                    </div>
                  ))}
                </div>
              </section>
            ) : null}

            <section>
              <h3 className="ag-right-section-title">执行记录</h3>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  marginBottom: 2,
                }}
              >
                <StreamStatusPill status={stream.status} reconnects={stream.reconnects} />
                <span className="ag-mono ag-muted">{stream.events.length} 条</span>
              </div>
              <TaskEventTimeline
                events={recentEvents}
                compact
                emptyText="连接建立后会显示最新执行进度"
              />
              {stream.errorMessage && stream.status !== 'connected' ? (
                <p className="ag-right-hint" style={{ color: '#92400e' }}>
                  执行记录：{stream.errorMessage}
                </p>
              ) : null}
            </section>
          </>
        )}
      </div>

      <div className="ag-right-footer">
        最终提交必须经你针对当前确认内容明确同意；结果未知时不会自动重提。
      </div>
    </aside>
  );
}
