import { useEffect, useState } from 'react';
import { Alert, App, Button, Popconfirm, Result, Skeleton, Space, Tag } from 'antd';
import { ArrowLeftOutlined, ReloadOutlined } from '@ant-design/icons';
import type { ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type { TaskState } from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { StateTag } from '../components/StateTag';
import { StreamStatusPill } from '../components/StreamStatusPill';
import { TaskEventTimeline } from '../components/TaskEventTimeline';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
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
  reviewStatusLabel,
  shortId,
} from '../utils/format';
import { fieldLabel } from '../utils/display';

interface ActionDescriptor {
  action: TaskControlAction;
  label: string;
  primary?: boolean;
  danger?: boolean;
}

function actionsForState(state: TaskState, waitingForSlot = false): ActionDescriptor[] {
  switch (state) {
    case 'queued':
      return waitingForSlot
        ? [{ action: 'cancel', label: '取消任务', danger: true }]
        : [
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
      return [{ action: 'verify', label: '打开网页核验', primary: true }];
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
  const qc = useQueryClient();
  const { setFocusTaskId } = useFocusTask();
  const jobsMap = useJobsMap();
  const taskQuery = useTask(taskId);
  const requestsQuery = useTaskRequests(taskId, 'all');
  const controlMutation = useControlTaskMutation();
  const stream = useTaskStream(taskId);
  const [pendingAction, setPendingAction] = useState<TaskControlAction | null>(null);
  const [resolvingOutcome, setResolvingOutcome] = useState<'succeeded' | 'failed' | null>(null);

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

  const resolveManualVerify = async (outcome: 'succeeded' | 'failed', autoRetry = false) => {
    if (!task || resolvingOutcome) return;
    setResolvingOutcome(outcome);
    try {
      const result = await getBridge().verifyTask(task.task_id, {
        expected_revision: task.revision,
        manual_outcome: outcome,
      });
      if (!result.ok) {
        message.error(describeApiError(new ApiClientError(result.status, result.error)));
        return;
      }
      if (outcome === 'failed' && autoRetry) {
        const retryRes = await getBridge().retryTask(task.task_id, {
          expected_revision: result.data.revision,
        });
        if (retryRes.ok) {
          message.success('已解除待核验，正在重新打开网页自动填表');
        } else {
          message.info('已转为失败状态，请点击「重试任务」重新投递');
        }
      } else {
        message.success(
          outcome === 'succeeded'
            ? '已标记为投递成功并记入投递记录'
            : '已转为失败状态，现在可以点击「重试任务」重新投递',
        );
      }
      void qc.invalidateQueries({ queryKey: ['task', task.task_id] });
      void qc.invalidateQueries({ queryKey: ['tasks'] });
      void qc.invalidateQueries({ queryKey: ['human-inbox'] });
      void qc.invalidateQueries({ queryKey: ['applications'] });
    } catch (exc) {
      message.error(describeApiError(exc));
    } finally {
      setResolvingOutcome(null);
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
  const actions = actionsForState(task.state, Boolean(task.waiting_for_slot));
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
          message="任务执行遇到问题"
          description="请查看下方执行记录了解具体原因；如果提交结果暂时无法确认，系统不会自动重复提交，请使用只读核验确认结果。"
        />
      ) : null}

      {task.state === 'verifying' ? (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 14 }}
          message="提交请求已发出，正在等待确认结果（为防止重复投递，不会自动重提）"
          description={
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginTop: 4 }}>
              <div>
                正常情况下提交后会直接变为「已投递」。当网页未跳到标准成功页或网络抖动时，系统会进入待核验。你可以点「打开网页核验」查看招聘网站上的真实投递状态，再确认最终结果：
              </div>
              <Space wrap>
                <Button
                  type="primary"
                  size="small"
                  loading={pendingAction === 'verify'}
                  onClick={() => void runAction('verify')}
                >
                  打开原岗位网页核验
                </Button>
                <Popconfirm
                  title="确认网站上已收到该申请？"
                  description="确认后将标记为「已投递成功」并写入投递记录。"
                  okText="确认已投递"
                  cancelText="取消"
                  onConfirm={() => void resolveManualVerify('succeeded')}
                >
                  <Button
                    size="small"
                    loading={resolvingOutcome === 'succeeded'}
                    disabled={resolvingOutcome !== null && resolvingOutcome !== 'succeeded'}
                  >
                    我已确认投递成功
                  </Button>
                </Popconfirm>
                <Popconfirm
                  title="确认网站上未收到该申请并重新填表？"
                  description="将解除待核验状态并立即重新开始自动填表。"
                  okText="立即重新填表"
                  cancelText="取消"
                  onConfirm={() => void resolveManualVerify('failed', true)}
                >
                  <Button
                    size="small"
                    danger
                    loading={resolvingOutcome === 'failed'}
                    disabled={resolvingOutcome !== null && resolvingOutcome !== 'failed'}
                  >
                    未投递，直接重新填表
                  </Button>
                </Popconfirm>
              </Space>
            </div>
          }
        />
      ) : null}

      {task.state === 'queued' && task.waiting_for_slot ? (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 14 }}
          message="任务正在排队等待执行名额"
          description="已提交开始请求，当前并发执行名额已满；其他任务完成或进入待人工、待审核后会按顺序自动开始，无需重复点击。"
        />
      ) : null}

      <div className="ag-panel" style={{ marginBottom: 14 }}>
        <div className="ag-panel-head">
          <h2 className="ag-panel-title">任务概览</h2>
          <span className="ag-panel-meta">
            <StateTag state={task.state} />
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
              label="表单类型"
              value={FORM_TYPE_LABELS[task.form_type] ?? '网页表单'}
            />
            <DetailItem label="目标网站" value={task.allowed_origin} />
            <DetailItem label="待处理事项" value={`${task.pending_request_count} 项`} />
            <DetailItem
              label="最新确认"
              value={reviewStatusLabel(task.latest_review_status)}
            />
            <DetailItem
              label="任务编号"
              wide
              value={<span className="ag-mono">{task.task_id}</span>}
            />
            <DetailItem label="创建时间" value={formatDateTime(task.created_at)} />
            <DetailItem label="最近更新" value={formatDateTime(task.updated_at)} />
          </div>
        </div>
      </div>

      <div className="ag-section-stack">
        <div className="ag-panel">
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">执行记录</h2>
            <span className="ag-panel-meta">
              <StreamStatusPill status={stream.status} reconnects={stream.reconnects} />
              <span className="ag-mono">{stream.events.length} 条</span>
            </span>
          </div>
          {stream.errorMessage && stream.status !== 'connected' && stream.status !== 'connecting' ? (
            <div className="ag-panel-note">执行记录：{stream.errorMessage}</div>
          ) : null}
          <div className="ag-panel-body flush ag-timeline-scroll">
            <TaskEventTimeline
              events={stream.events}
              autoScroll
              emptyText="连接建立后将实时显示执行进度"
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
                        {req.field_label || fieldLabel(req.field_key)}{' '}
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
                          ? ` · 保存范围 ${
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
                    requests.some(
                      (req) =>
                        req.kind === 'login' ||
                        req.kind === 'captcha' ||
                        req.interaction === 'manual',
                    )
                      ? '任务正在等待你在可见浏览器窗口完成登录/安全验证或页面接管；完成后在人工介入页点击「我已完成，请继续」。'
                      : '任务正在人工介入点等待信息补充；提交回答后会自动继续执行。'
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
                  {reviewStatusLabel(review.status)}
                </Tag>
              </span>
            </div>
            <div className="ag-panel-body">
              <div className="ag-detail-grid" style={{ marginBottom: 12 }}>
                <DetailItem
                  label="确认编号"
                  value={<span className="ag-mono">{review.review_id}</span>}
                />
                <DetailItem label="提交网址" value={review.target_origin} />
                <DetailItem
                  label="内容校验值"
                  value={<span className="ag-mono">{shortId(review.digest, 16)}</span>}
                />
                <DetailItem label="过期时间" value={formatDateTime(review.expires_at)} />
              </div>
              <details className="ag-event-raw">
                <summary>查看完整确认清单</summary>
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
