import { useState } from 'react';
import { Button, Skeleton, Tag } from 'antd';
import { CheckOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { PageHeader } from '../components/PageHeader';
import { StateTag } from '../components/StateTag';
import { CreateTaskModal } from '../components/CreateTaskModal';
import { navigate } from '../state/route';
import { useFocusTask } from '../state/focusTask';
import {
  jobHeadline,
  useApplications,
  useJobsMap,
  useMemoriesOverview,
  useProfileFields,
  useResumes,
  useTasksOverview,
} from '../api/hooks';
import {
  APPLICATION_RESULT_LABELS,
  formatDateTime,
  formatRelative,
  TASK_STATE_META,
  taskAttentionReason,
} from '../utils/format';

function Metric({
  label,
  value,
  hint,
}: {
  label: string;
  value: string;
  hint: string;
}) {
  return (
    <div className="ag-metric">
      <div className="ag-metric-label">{label}</div>
      <div className="ag-metric-value">{value}</div>
      <div className="ag-metric-hint">{hint}</div>
    </div>
  );
}

export function WorkbenchPage() {
  const [createOpen, setCreateOpen] = useState(false);
  const { setFocusTaskId } = useFocusTask();
  const tasksQuery = useTasksOverview();
  const jobsMap = useJobsMap();
  const applicationsQuery = useApplications();
  const resumesQuery = useResumes();
  const fieldsQuery = useProfileFields();
  const memoriesQuery = useMemoriesOverview();

  const tasks = tasksQuery.data?.items ?? [];
  const pendingTasks = tasks.filter((t) => taskAttentionReason(t.state) !== null);
  const inProgressCount = tasks.filter((t) =>
    ['queued', 'running', 'submitting'].includes(t.state),
  ).length;
  const succeededCount = tasks.filter((t) => t.state === 'succeeded').length;

  const resumes = resumesQuery.data?.items ?? [];
  const pendingFieldCount = resumes.reduce((acc, item) => acc + item.pending_count, 0);
  const fields = fieldsQuery.data?.items ?? [];
  const confirmedFields = fields.filter(
    (f) => f.status === 'confirmed' && f.current_revision_id,
  ).length;
  const memories = memoriesQuery.data?.items ?? [];
  const applications = applicationsQuery.data?.items ?? [];

  const todayLabel = new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
    weekday: 'long',
  }).format(new Date());

  const setupSteps = [
    {
      title: '上传并确认简历',
      done: resumes.length > 0 && pendingFieldCount === 0,
      desc:
        resumes.length === 0
          ? '尚未上传 PDF 简历'
          : `${resumes.length} 份简历版本 · ${pendingFieldCount} 个待确认字段`,
      link: 'resumes',
      linkText: '管理简历',
    },
    {
      title: '确认个人档案',
      done: confirmedFields > 0,
      desc:
        confirmedFields > 0
          ? `已确认 ${confirmedFields} 个档案字段`
          : '尚未确认任何档案字段，填表时会请求人工补充',
      link: 'profile',
      linkText: '查看档案',
    },
    {
      title: '积累 AI 记忆',
      done: memories.length > 0,
      desc:
        memories.length > 0
          ? `已保存 ${memories.length} 条持续记忆，可在后续任务中复用`
          : '暂无记忆，人工补充时选择「长期保存」即可沉淀',
      link: 'memories',
      linkText: '查看记忆',
    },
  ];

  const openTask = (taskId: string) => {
    setFocusTaskId(taskId);
    navigate(`tasks/${taskId}`);
  };

  const loadingTasks = tasksQuery.isLoading && !tasksQuery.data;

  return (
    <>
      <PageHeader
        title="求职工作台"
        subtitle={`${todayLabel} · 待处理事项、投递进度与运行状态一览`}
        actions={
          <>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => {
                void tasksQuery.refetch();
                void applicationsQuery.refetch();
                void resumesQuery.refetch();
                void fieldsQuery.refetch();
                void memoriesQuery.refetch();
              }}
              loading={tasksQuery.isFetching && !loadingTasks}
            >
              刷新
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              新建投递任务
            </Button>
          </>
        }
      />

      <div className="ag-metrics">
        <Metric
          label="待处理事项"
          value={loadingTasks ? '—' : String(pendingTasks.length)}
          hint="需你补充信息、审核、核验或重试"
        />
        <Metric
          label="进行中任务"
          value={loadingTasks ? '—' : String(inProgressCount)}
          hint="排队、执行中或提交中"
        />
        <Metric
          label="已成功任务"
          value={loadingTasks ? '—' : String(succeededCount)}
          hint="提交结果已核验成功"
        />
        <Metric
          label="投递记录"
          value={applicationsQuery.isLoading && !applicationsQuery.data ? '—' : String(applications.length)}
          hint="已核验的模拟提交凭证"
        />
      </div>

      <div className="ag-workbench-grid">
        <div className="ag-panel">
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">待处理事项</h2>
            <span className="ag-panel-meta">
              {pendingTasks.length > 0 ? `${pendingTasks.length} 项等待你处理` : '暂无待处理'}
            </span>
          </div>
          <div className="ag-panel-body flush">
            {loadingTasks ? (
              <div style={{ padding: 14 }}>
                <Skeleton active paragraph={{ rows: 3 }} title={false} />
              </div>
            ) : pendingTasks.length === 0 ? (
              <div className="ag-empty-inline">
                当前没有需要你处理的事项。
                <br />
                创建任务后，Agent 的执行进度与人工介入请求会实时出现在这里。
              </div>
            ) : (
              <div className="ag-list">
                {pendingTasks.map((task) => {
                  const headline = jobHeadline(jobsMap.get(task.job_ref), task.job_ref);
                  return (
                    <button
                      key={task.task_id}
                      type="button"
                      className="ag-list-row"
                      onClick={() => openTask(task.task_id)}
                    >
                      <div className="ag-list-main">
                        <div className="ag-list-title">{headline.title}</div>
                        <div className="ag-list-sub">
                          {headline.company} · {taskAttentionReason(task.state)} ·{' '}
                          {formatRelative(task.updated_at)}
                        </div>
                      </div>
                      <StateTag state={task.state} />
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        </div>

        <div className="ag-panel">
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">投递准备</h2>
            <span className="ag-panel-meta">资料越完整，人工介入越少</span>
          </div>
          <div className="ag-setup-steps">
            {setupSteps.map((step, index) => (
              <div className="ag-setup-step" key={step.title}>
                <span className={`ag-step-mark${step.done ? ' done' : ''}`}>
                  {step.done ? <CheckOutlined /> : index + 1}
                </span>
                <div className="ag-step-main">
                  <div className="ag-step-title">{step.title}</div>
                  <div className="ag-step-desc">{step.desc}</div>
                </div>
                <Button
                  type="link"
                  size="small"
                  onClick={() => navigate(step.link)}
                  style={{ paddingInline: 0 }}
                >
                  {step.linkText}
                </Button>
              </div>
            ))}
          </div>
          <div className="ag-setup-footer">
            <span className="ag-setup-footer-text">Agent 自动填表并在审核前停下等待你确认</span>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              新建投递任务
            </Button>
          </div>
        </div>
      </div>

      <div className="ag-workbench-grid">
        <div className="ag-panel">
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">最近任务</h2>
            <span className="ag-panel-meta">共 {tasks.length} 条</span>
          </div>
          <div className="ag-panel-body flush">
            {loadingTasks ? (
              <div style={{ padding: 14 }}>
                <Skeleton active paragraph={{ rows: 4 }} title={false} />
              </div>
            ) : tasks.length === 0 ? (
              <div className="ag-empty-inline">
                还没有投递任务，点击右上角「新建投递任务」开始第一次投递。
              </div>
            ) : (
              <div className="ag-list">
                {tasks.slice(0, 6).map((task) => {
                  const headline = jobHeadline(jobsMap.get(task.job_ref), task.job_ref);
                  return (
                    <button
                      key={task.task_id}
                      type="button"
                      className="ag-list-row"
                      onClick={() => openTask(task.task_id)}
                    >
                      <div className="ag-list-main">
                        <div className="ag-list-title">{headline.title}</div>
                        <div className="ag-list-sub">
                          {headline.company} · {TASK_STATE_META[task.state]?.label ?? task.state}{' '}
                          · {formatRelative(task.updated_at)}
                        </div>
                      </div>
                      <StateTag state={task.state} />
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        </div>

        <div className="ag-panel">
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">最近投递</h2>
            <span className="ag-panel-meta">{applications.length} 条记录</span>
          </div>
          <div className="ag-panel-body flush">
            {applicationsQuery.isLoading && !applicationsQuery.data ? (
              <div style={{ padding: 14 }}>
                <Skeleton active paragraph={{ rows: 3 }} title={false} />
              </div>
            ) : applications.length === 0 ? (
              <div className="ag-empty-inline">
                暂无投递记录，完成审核确认与提交核验后会出现在这里。
              </div>
            ) : (
              <div className="ag-list">
                {applications.slice(0, 5).map((app) => {
                  const headline = jobHeadline(jobsMap.get(app.job_ref), app.job_ref);
                  const meta = app.evidence?.receipt_id;
                  const receipt =
                    app.receipt_id ?? (typeof meta === 'string' ? meta : null);
                  return (
                    <div className="ag-list-row" key={app.id} style={{ cursor: 'default' }}>
                      <div className="ag-list-main">
                        <div className="ag-list-title">{headline.title}</div>
                        <div className="ag-list-sub">
                          {headline.company} · {formatDateTime(app.submitted_at)}
                          {receipt ? ` · 回执 ${receipt}` : ''}
                        </div>
                      </div>
                      <Tag
                        bordered={false}
                        color={
                          app.result === 'verified_success'
                            ? 'success'
                            : app.result === 'unknown'
                              ? 'warning'
                              : undefined
                        }
                        style={{ marginInlineEnd: 0 }}
                      >
                        {APPLICATION_RESULT_LABELS[app.result] ?? app.result}
                      </Tag>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      </div>

      <CreateTaskModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={(taskId) => openTask(taskId)}
      />
    </>
  );
}
