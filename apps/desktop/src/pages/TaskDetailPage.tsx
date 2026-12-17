import { useEffect, useState } from 'react';
import { Alert, App, Button, Popconfirm, Result, Skeleton, Tag } from 'antd';
import { ArrowLeftOutlined, ReloadOutlined } from '@ant-design/icons';
import type { ReactNode } from 'react';
import type { TaskState } from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { StateTag } from '../components/StateTag';
import { StreamStatusPill } from '../components/StreamStatusPill';
import { TaskEventTimeline } from '../components/TaskEventTimeline';
import { ApiClientError, describeApiError } from '../api/bridge';
import {
  jobHeadline,
  useControlTaskMutation,
  useJobsMap,
  useTask,
  useTaskRequests,
  useTaskReview,
} from '../api/hooks';
import type { TaskControlAction } from '../api/taskActions';
import { TASK_ACTION_SUCCESS_MESSAGES } from '../api/taskActions';
import { useTaskStream } from '../state/taskStreamStore';
import { navigate } from '../state/route';
import { useFocusTask } from '../state/focusTask';
import {
  FORM_TYPE_LABELS,
  formatDateTime,
  REMEMBER_SCOPE_LABELS,
  shortId,
} from '../utils/format';
import { fieldLabel } from '../utils/display';

interface ActionDescriptor {
  action: TaskControlAction;
  label: string;
  primary?: boolean;
  danger?: boolean;
}

function actionsForState(state: TaskState): ActionDescriptor[] {
  switch (state) {
    case 'queued':
      return [
        { action: 'start', label: '开始执行', primary: true },
        { action: 'cancel', label: '取消任务', danger: true },
      ];
    case 'running':
      return [
        { action: 'pause', label: '暂停' },
        { action: 'cancel', label: '取消任务', danger: true },
      ];
    case 'waiting_human':
      return [{ action: 'cancel', label: '取消任务', danger: true }];
    case 'paused':
      return [
        { action: 'resume', label: '继续执行', primary: true },
        { action: 'cancel', label: '取消任务', danger: true },
      ];
    case 'review':
      return [{ action: 'cancel', label: '取消任务', danger: true }];
    case 'verifying':
      return [{ action: 'verify', label: '重新核验', primary: true }];
    case 'failed':
      return [
        { action: 'retry', label: '重试任务', primary: true },
        { action: 'cancel', label: '取消任务', danger: true },
      ];
    default:
      return [];
  }
}

function DetailItem({
  label,
  value,
  wide = false,
}: {
  label: string;
  value: ReactNode;
  wide?: boolean;
}) {
  return (
    <div className={`ag-detail-item${wide ? ' wide' : ''}`}>
      <div className="ag-detail-label">{label}</div>
      <div className="ag-detail-value">{value}</div>
    </div>
  );
}

export function TaskDetailPage({ taskId }: { taskId: string }) {
  const { message } = App.useApp();
  const { setFocusTaskId } = useFocusTask();
  const jobsMap = useJobsMap();
  const taskQuery = useTask(taskId);
  const requestsQuery = useTaskRequests(taskId, 'all');
  const controlMutation = useControlTaskMutation();
  const stream = useTaskStream(taskId);
  const [pendingAction, setPendingAction] = useState<TaskControlAction | null>(null);

  const task = taskQuery.data;
  const reviewQuery = useTaskReview(taskId, Boolean(task?.latest_review_id));

  useEffect(() => {
    setFocusTaskId(taskId);
  }, [taskId, setFocusTaskId]);

  const runAction = async (action: TaskControlAction) => {
    if (!task || pendingAction) return;
    setPendingAction(action);
    try {
      const result = await controlMutation.mutateAsync({
        taskId: task.task_id,
        action,
        expectedRevision: task.revision,
      });
      if (result.ok) {
        message.success(TASK_ACTION_SUCCESS_MESSAGES[action]);
      } else {
        const err = new ApiClientError(result.status, result.error);
        if (result.error.code === 'VERSION_CONFLICT' || result.error.code === 'STATE_CONFLICT') {
          message.warning(describeApiError(err));
        } else {
          message.error(describeApiError(err));
        }
      }
    } catch (exc) {
      message.error(describeApiError(exc));
    } finally {
      setPendingAction(null);
    }
  };

  if (taskQuery.isLoading && !task) {
    return (
      <>
        <PageHeader title="任务详情" subtitle="实时进度、人工请求与提交前确认" />
        <div className="ag-panel">
          <div className="ag-panel-body">
            <Skeleton active paragraph={{ rows: 6 }} />
          </div>
        </div>
      </>
    );
  }

  if (!task) {
    return (
      <>
        <PageHeader title="任务详情" subtitle="实时进度、人工请求与提交前确认" />
        <div className="ag-panel">
          <div className="ag-panel-body">
            <Result
              status="warning"
              title="无法加载任务"
              subTitle={taskQuery.error ? describeApiError(taskQuery.error) : '任务不存在'}
              extra={
                <Button type="primary" onClick={() => navigate('tasks')}>
                  返回任务列表
                </Button>
              }
            />
          </div>
        </div>
      </>
    );
  }

  const job = jobsMap.get(task.job_ref);
  const headline = jobHeadline(job, task.job_ref);
  const actions = actionsForState(task.state);
  const requests = requestsQuery.data?.items ?? [];
  const review = reviewQuery.data;

  return (
    <>
      <PageHeader
        title={headline.title}
        subtitle={`${headline.company} · 任务 ${task.task_id}`}
        actions={
          <>
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('tasks')}>
              返回列表
            </Button>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => {
                void taskQuery.refetch();
                void requestsQuery.refetch();
                if (task.latest_review_id) void reviewQuery.refetch();
              }}
              loading={taskQuery.isFetching}
            >
              刷新
            </Button>
            {actions.map((descriptor) =>
              descriptor.action === 'cancel' ? (
                <Popconfirm
                  key={descriptor.action}
                  title="确认取消该任务？"
                  description="取消不会删除历史记录，也不代表撤回已提交的申请。"
                  okText="确认取消"
                  cancelText="再想想"
                  disabled={pendingAction !== null}
                  onConfirm={() => void runAction('cancel')}
                >
                  <Button
                    danger
                    loading={pendingAction === 'cancel'}
                    disabled={pendingAction !== null && pendingAction !== 'cancel'}
                  >
                    {descriptor.label}
                  </Button>
                </Popconfirm>
              ) : (
                <Button
                  key={descriptor.action}
                  type={descriptor.primary ? 'primary' : 'default'}
                  loading={pendingAction === descriptor.action}
                  disabled={pendingAction !== null && pendingAction !== descriptor.action}
                  onClick={() => void runAction(descriptor.action)}
                >
                  {descriptor.label}
                </Button>
              ),
            )}
          </>
        }
      />

      {task.error_code ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 14 }}
          message={`任务错误码：${task.error_code}`}
          description="请查看下方事件时间线定位失败原因；若涉及提交结果未知，系统禁止自动重提，请使用只读核验确认结果。"
        />
      ) : null}

      <div className="ag-panel" style={{ marginBottom: 14 }}>
        <div className="ag-panel-head">
          <h2 className="ag-panel-title">任务概览</h2>
          <span className="ag-panel-meta">
            <StateTag state={task.state} />
            <span className="ag-mono">rev {task.revision}</span>
          </span>
        </div>
        <div className="ag-panel-body">
          <div className="ag-detail-grid">
            <DetailItem
              label="任务状态"
              value={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  <StateTag state={task.state} />
                  {task.control_request ? (
                    <span className="ag-muted" style={{ fontSize: 11.5 }}>
                      {task.control_request === 'pause' ? '等待安全边界暂停' : '等待安全边界取消'}
                    </span>
                  ) : null}
                </span>
              }
            />
            <DetailItem
              label="任务版本"
              value={<span className="ag-mono">r{task.revision}</span>}
            />
            <DetailItem
              label="表单形态"
              value={FORM_TYPE_LABELS[task.form_type] ?? task.form_type}
            />
            <DetailItem
              label="允许域名"
              value={<span className="ag-mono">{task.allowed_origin}</span>}
            />
            <DetailItem
              label="最近事件"
              value={<span className="ag-mono">#{task.last_event_id}</span>}
            />
            <DetailItem label="待处理请求" value={`${task.pending_request_count} 项`} />
            <DetailItem
              label="最新审核"
              value={
                task.latest_review_status
                  ? `${task.latest_review_status} · ${shortId(task.latest_review_id ?? '')}`
                  : '暂无'
              }
            />
            <DetailItem
              label="简历版本"
              value={<span className="ag-mono">{task.resume_version_id}</span>}
            />
            <DetailItem
              label="任务 ID"
              wide
              value={<span className="ag-mono">{task.task_id}</span>}
            />
            <DetailItem
              label="Checkpoint"
              value={
                <span className="ag-mono">
                  {task.checkpoint_ref ? shortId(task.checkpoint_ref, 10) : '—'}
                </span>
              }
            />
            <DetailItem label="创建时间" value={formatDateTime(task.created_at)} />
            <DetailItem label="最近更新" value={formatDateTime(task.updated_at)} />
          </div>
        </div>
      </div>

      <div className="ag-section-stack">
        <div className="ag-panel">
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">实时事件</h2>
            <span className="ag-panel-meta">
              <StreamStatusPill status={stream.status} reconnects={stream.reconnects} />
              <span className="ag-mono">
                游标 #{stream.lastEventId || '—'} · {stream.events.length} 条
              </span>
            </span>
          </div>
          {stream.errorMessage && stream.status !== 'connected' && stream.status !== 'connecting' ? (
            <div className="ag-panel-note">事件流：{stream.errorMessage}</div>
          ) : null}
          <div className="ag-panel-body flush ag-timeline-scroll">
            <TaskEventTimeline
              events={stream.events}
              autoScroll
              emptyText="连接建立后将实时显示 Agent 执行事件"
            />
          </div>
        </div>

        {task.state === 'waiting_human' || requests.length > 0 ? (
          <div className="ag-panel">
            <div className="ag-panel-head">
              <h2 className="ag-panel-title">人工请求</h2>
              <span className="ag-panel-meta">{task.pending_request_count} 项待处理</span>
            </div>
            <div className="ag-panel-body">
              {requests.length === 0 ? (
                <div className="ag-empty-inline">当前没有人工请求</div>
              ) : (
                requests.map((req) => (
                  <div className="ag-request-row" key={req.request_id}>
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div className="ag-request-title">
                        {req.field_label || req.field_key}{' '}
                        {req.required ? (
                          <Tag bordered={false} color="warning" style={{ marginLeft: 4 }}>
                            必填
                          </Tag>
                        ) : (
                          <Tag bordered={false} style={{ marginLeft: 4 }}>
                            选填
                          </Tag>
                        )}
                      </div>
                      <div className="ag-request-meta">
                        {fieldLabel(req.field_key)} ·{' '}
                        {req.status === 'pending'
                          ? `等待回答 · 创建于 ${formatDateTime(req.created_at)}`
                          : `已回答 · 处理于 ${formatDateTime(req.resolved_at)}`}
                        {req.remember_scope
                          ? ` · 记忆范围 ${
                              REMEMBER_SCOPE_LABELS[req.remember_scope] ?? req.remember_scope
                            }`
                          : ''}
                      </div>
                    </div>
                    <Tag
                      bordered={false}
                      color={req.status === 'pending' ? 'warning' : 'success'}
                      style={{ marginInlineEnd: 0 }}
                    >
                      {req.status === 'pending' ? '待处理' : '已处理'}
                    </Tag>
                  </div>
                ))
              )}
              {task.state === 'waiting_human' ? (
                <Alert
                  style={{ marginTop: 12 }}
                  type="info"
                  showIcon
                  message={
                    requests.some((req) => req.kind === 'login' || req.kind === 'captcha')
                      ? '任务正在等待你在可见浏览器窗口完成登录/安全验证；完成后在人工介入页点击「我已完成，请继续」。'
                      : '任务正在人工介入点等待信息补充；提交回答后 Agent 会自动继续执行。'
                  }
                  action={
                    <Button size="small" onClick={() => navigate('human')}>
                      前往人工介入与审核
                    </Button>
                  }
                />
              ) : null}
            </div>
          </div>
        ) : null}

        {review ? (
          <div className="ag-panel">
            <div className="ag-panel-head">
              <h2 className="ag-panel-title">提交前确认</h2>
              <span className="ag-panel-meta">
                <Tag
                  bordered={false}
                  color={review.status === 'approved' ? 'success' : 'geekblue'}
                  style={{ marginInlineEnd: 0 }}
                >
                  {review.status}
                </Tag>
              </span>
            </div>
            <div className="ag-panel-body">
              <div className="ag-detail-grid" style={{ marginBottom: 12 }}>
                <DetailItem
                  label="审核版本"
                  value={<span className="ag-mono">{review.review_id}</span>}
                />
                <DetailItem label="目标域名" value={review.target_origin} />
                <DetailItem
                  label="内容摘要"
                  value={<span className="ag-mono">{review.digest}</span>}
                />
                <DetailItem label="过期时间" value={formatDateTime(review.expires_at)} />
              </div>
              <details className="ag-event-raw">
                <summary>查看提交前确认清单</summary>
                <pre>{JSON.stringify(review.manifest, null, 2)}</pre>
              </details>
              <Alert
                style={{ marginTop: 12 }}
                type="info"
                showIcon
                message="清单中的敏感内容已隐藏；提交前必须由你明确确认，之后如果页面或信息发生变化，需要重新确认。"
                action={
                  task.state === 'review' ? (
                    <Button size="small" onClick={() => navigate('human')}>
                      前往审核授权
                    </Button>
                  ) : undefined
                }
              />
            </div>
          </div>
        ) : null}
      </div>
    </>
  );
}
