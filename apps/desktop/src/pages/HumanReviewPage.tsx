import { useEffect, useRef, useState } from 'react';
import {
  Alert,
  App,
  Button,
  Checkbox,
  Empty,
  Input,
  Popconfirm,
  Select,
  Skeleton,
  Space,
  Table,
  Tag,
} from 'antd';
import type { TableProps } from 'antd';
import { ArrowRightOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type {
  HumanRequest,
  RememberScope,
  ReviewSnapshot,
  SensitivityLevel,
  TaskDetail,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { StateTag } from '../components/StateTag';
import { TaskEventTimeline } from '../components/TaskEventTimeline';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { resolveIdempotencyKey, type IdempotencyAttempt } from '../api/idempotency';
import {
  invalidateMemoryQueries,
  invalidateTaskQueries,
  jobHeadline,
  useHumanInbox,
  useJobsMap,
  useTask,
  useTaskRequests,
  useTaskReview,
} from '../api/hooks';
import { restartTaskStream, useTaskStream } from '../state/taskStreamStore';
import { navigate } from '../state/route';
import { useFocusTask } from '../state/focusTask';
import {
  formatDateTime,
  formatRelative,
  REMEMBER_SCOPE_LABELS,
  shortId,
} from '../utils/format';
import { displayValue, fieldLabel } from '../utils/display';

function text(value: unknown, fallback = '—'): string {
  if (typeof value === 'string') return value || fallback;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return fallback;
}

function RequestAnswerCard({
  task,
  request,
}: {
  task: TaskDetail;
  request: HumanRequest;
}) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [answer, setAnswer] = useState(request.suggested_answer ?? '');
  const [onlyThisTask, setOnlyThisTask] = useState(false);
  const [sensitivity, setSensitivity] = useState<SensitivityLevel>('public');
  const [submitting, setSubmitting] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const attemptRef = useRef<IdempotencyAttempt | null>(null);
  const inFlightRef = useRef(false);

  useEffect(() => {
    setAnswer(request.suggested_answer ?? '');
    setOnlyThisTask(false);
    setSensitivity('public');
    setErrorText(null);
  }, [request.request_id, request.suggested_answer]);

  const submit = async () => {
    const trimmed = answer.trim();
    if (!trimmed || inFlightRef.current) return;
    inFlightRef.current = true;
    setSubmitting(true);
    setErrorText(null);
    try {
      const rememberScope: RememberScope = onlyThisTask ? 'task_only' : 'profile';
      const payload = {
        request_id: request.request_id,
        answer: trimmed,
        remember_scope: rememberScope,
        sensitivity,
        expected_revision: task.revision,
      };
      const attempt = resolveIdempotencyKey(attemptRef.current, JSON.stringify(payload));
      attemptRef.current = attempt.next;
      const res = await getBridge().answerTask(task.task_id, payload, attempt.key);
      if (!res.ok) {
        const err = new ApiClientError(res.status, res.error);
        if (res.error.code === 'VERSION_CONFLICT' || res.error.code === 'STATE_CONFLICT') {
          message.warning(describeApiError(err));
          invalidateTaskQueries(qc, task.task_id);
        } else {
          setErrorText(describeApiError(err));
        }
        return;
      }
      attemptRef.current = null;
      setAnswer('');
      invalidateTaskQueries(qc, task.task_id);
      invalidateMemoryQueries(qc);

      if (res.data.state === 'queued') {
        const startRes = await getBridge().startTask(task.task_id, {
          expected_revision: res.data.revision,
        });
        if (startRes.ok) {
          message.success('回答已提交，任务已继续执行');
          restartTaskStream(task.task_id);
        } else {
          message.warning(
            `回答已保存，但自动继续执行未成功：${describeApiError(
              new ApiClientError(startRes.status, startRes.error),
            )}。可在任务详情中点击「开始执行」。`,
          );
        }
        invalidateTaskQueries(qc, task.task_id);
      } else {
        message.success('回答已提交，仍有其他待补充请求');
      }
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      inFlightRef.current = false;
      setSubmitting(false);
    }
  };

  return (
    <div className="ag-answer-card" data-request-id={request.request_id}>
      <div className="ag-answer-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <div className="ag-answer-title">
            {request.field_label || fieldLabel(request.field_key)}{' '}
            {request.required ? (
              <Tag bordered={false} color="warning" style={{ marginLeft: 4 }}>
                必填
              </Tag>
            ) : (
              <Tag bordered={false} style={{ marginLeft: 4 }}>
                选填
              </Tag>
            )}
          </div>
          <div className="ag-answer-meta">
            {request.field_label || fieldLabel(request.field_key)} · 创建于{' '}
            {formatDateTime(request.created_at)}
          </div>
          {request.question && request.question !== request.field_label ? (
            <div className="ag-answer-meta">{request.question}</div>
          ) : null}
        </div>
      </div>

      {request.suggested_answer ? (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          message="AI 已草拟参考答案"
          description="请核对并按你的真实情况修改；只有点击「提交回答并继续」后才会填写到表单并记入 AI 记忆。"
        />
      ) : null}

      <div className="ag-field-block" style={{ marginBottom: 12 }}>
        <label htmlFor={`answer-${request.request_id}`}>回答内容</label>
        <Input.TextArea
          id={`answer-${request.request_id}`}
          value={answer}
          onChange={(event) => setAnswer(event.target.value)}
          placeholder="请输入要填写的内容；系统填写后会自动核对"
          autoSize={{ minRows: 2, maxRows: 5 }}
          maxLength={4000}
        />
      </div>

      <div className="ag-inline-fields" style={{ marginBottom: 12 }}>
        <div className="ag-field-block">
          <label>自动记忆</label>
          <div className="ag-hint">
            这条回答会自动记入 AI 记忆，后续投递遇到同类问题会直接复用，可在「AI 记忆」里查看或修改。
          </div>
          <Checkbox
            checked={onlyThisTask}
            onChange={(event) => setOnlyThisTask(event.target.checked)}
            style={{ marginTop: 6 }}
          >
            仅用于本次投递，不要记住
          </Checkbox>
        </div>
        <div className="ag-field-block" style={{ maxWidth: 230 }}>
          <label>保存方式</label>
          <Select<SensitivityLevel>
            size="small"
            value={sensitivity}
            onChange={setSensitivity}
            options={[
              { value: 'public', label: '普通（可以直接显示）' },
              { value: 'private', label: '私密（加密保存，不显示）' },
              { value: 'secret', label: '机密（加密保存，不显示）' },
            ]}
          />
          <div className="ag-hint">私密和机密内容会加密保存，页面不显示具体内容。</div>
        </div>
      </div>

      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ marginBottom: 10 }} />
      ) : null}

      <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
        <Button
          type="primary"
          onClick={() => void submit()}
          loading={submitting}
          disabled={!answer.trim() || submitting}
        >
          提交回答并继续
        </Button>
      </div>
    </div>
  );
}

function playTakeoverTone(): void {
  try {
    const Ctor =
      window.AudioContext ??
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return;
    const ctx = new Ctor();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.value = 880;
    gain.gain.value = 0.05;
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.18);
    window.setTimeout(() => {
      void ctx.close().catch(() => {});
    }, 400);
  } catch {
    // prompt tone is best-effort only
  }
}

function TakeoverCard({ task, request }: { task: TaskDetail; request: HumanRequest }) {
  const { message, modal } = App.useApp();
  const qc = useQueryClient();
  const [busy, setBusy] = useState<'continue' | 'open' | 'clear' | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);
  const inFlightRef = useRef(false);
  const isCaptcha = request.kind === 'captcha';
  const isPageTakeover = !isCaptcha && request.kind !== 'login';

  useEffect(() => {
    playTakeoverTone();
  }, [request.request_id]);

  const continueTakeover = async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setBusy('continue');
    setErrorText(null);
    try {
      const res = await getBridge().continueTakeover(task.task_id, {
        expected_revision: task.revision,
      });
      if (!res.ok) {
        const err = new ApiClientError(res.status, res.error);
        if (res.error.code === 'VERSION_CONFLICT' || res.error.code === 'STATE_CONFLICT') {
          message.warning(describeApiError(err));
          invalidateTaskQueries(qc, task.task_id);
        } else {
          setErrorText(describeApiError(err));
        }
        return;
      }
      message.info(
        isPageTakeover
          ? '已请求重新检查页面；若尚未打开正确的申请表单页面，任务会继续保持等待'
          : '已请求重新检查页面；若尚未完成登录/验证，任务会继续保持等待',
      );
      invalidateTaskQueries(qc, task.task_id);
      restartTaskStream(task.task_id);
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      inFlightRef.current = false;
      setBusy(null);
    }
  };

  const openWindow = async () => {
    setBusy('open');
    setErrorText(null);
    try {
      const res = await getBridge().openTakeoverWindow(task.task_id);
      if (!res.ok) {
        setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
      } else {
        message.info('已请求聚焦可见浏览器窗口；请在该窗口中由你本人完成操作');
      }
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setBusy(null);
    }
  };

  const clearSession = () => {
    modal.confirm({
      title: '清除当前站点登录会话',
      content:
        '将关闭该站点的自动登录会话并删除本机隔离浏览器 profile 中的登录状态；不会删除任务、简历或申请记录。之后需要重新登录。',
      okText: '清除会话',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        setBusy('clear');
        try {
          const res = await getBridge().clearTakeoverSession();
          if (!res.ok) {
            message.error(describeApiError(new ApiClientError(res.status, res.error)));
          } else {
            message.success('已清除本机隔离的站点登录会话');
          }
        } catch (exc) {
          message.error(describeApiError(exc));
        } finally {
          setBusy(null);
        }
      },
    });
  };

  const description = isCaptcha
    ? '页面需要你本人完成安全验证/验证码。请点击「打开/聚焦浏览器窗口」，在可见浏览器中亲手完成验证，然后回到这里点击「我已完成，请继续」。系统不会识别、读取、连接手机获取或保存验证码，也不会自动点击或提交。'
    : isPageTakeover
      ? '当前页面看起来是网站首页或职位搜索页，不是职位申请表单。请点击「打开/聚焦浏览器窗口」，在可见浏览器中打开该职位的申请表单页面，然后回到这里点击「我已完成，请继续」。'
      : '需要你在浏览器登录窗口中用手机 App 扫码登录（推荐），或手动输入短信验证码/密码。请点击「打开/聚焦浏览器窗口」，由你本人完成后回到这里点击「我已完成，请继续」。系统不会读取、保存密码或验证码，也不会自动登录或绕过验证。';
  const alertTitle = isCaptcha
    ? '需要你本人完成安全验证'
    : isPageTakeover
      ? '需要你打开职位申请页面'
      : '需要你本人完成网站登录';

  return (
    <div
      className="ag-answer-card"
      data-request-id={request.request_id}
      data-takeover-kind={request.kind}
    >
      <Alert
        type="warning"
        showIcon
        message={alertTitle}
        description={description}
        style={{ marginBottom: 12 }}
      />
      <div className="ag-answer-meta" style={{ marginBottom: 12 }}>
        {request.field_label || fieldLabel(request.field_key)} · 创建于{' '}
        {formatDateTime(request.created_at)}
      </div>
      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ marginBottom: 10 }} />
      ) : null}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, justifyContent: 'flex-end' }}>
        <Button onClick={() => void openWindow()} loading={busy === 'open'} disabled={busy !== null}>
          打开/聚焦浏览器窗口
        </Button>
        <Button onClick={clearSession} loading={busy === 'clear'} disabled={busy !== null}>
          清除当前站点登录会话
        </Button>
        <Button
          type="primary"
          onClick={() => void continueTakeover()}
          loading={busy === 'continue'}
          disabled={busy !== null}
        >
          我已完成，请继续
        </Button>
      </div>
    </div>
  );
}

function ApprovalControls({ task, review }: { task: TaskDetail; review: ReviewSnapshot }) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [checked, setChecked] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const attemptRef = useRef<IdempotencyAttempt | null>(null);
  const inFlightRef = useRef(false);

  const expired = Boolean(
    review.expires_at && new Date(review.expires_at).getTime() <= Date.now(),
  );

  if (task.state !== 'review') return null;

  if (review.status === 'invalid') {
    return (
      <Alert
        type="warning"
        showIcon
        message="提交前确认已失效"
        description="确认之后页面、信息或档案发生了变化，当前确认不能再用于提交。请取消当前任务并重新创建投递，生成新的确认清单。"
      />
    );
  }

  if (review.status === 'approved') {
    return (
      <Alert
        type="info"
        showIcon
        message="已授权提交"
        description="系统正在执行一次提交并核对结果，请勿重复授权。如果任务长时间停留在待审核，可在任务详情查看实时进度。"
      />
    );
  }

  if (expired) {
    return (
      <Alert
        type="warning"
        showIcon
        message="确认已过期"
        description="确认清单已超过有效期，请取消当前任务并重新创建投递，重新核对确认清单。"
      />
    );
  }

  if (review.status !== 'pending') {
    return (
      <Alert
        type="info"
        showIcon
        message="当前确认状态不可再次授权"
        description="如需核对提交结果，请使用任务的只读核验入口。"
      />
    );
  }

  const approve = async () => {
    if (!checked || inFlightRef.current) return;
    inFlightRef.current = true;
    setSubmitting(true);
    setErrorText(null);
    try {
      const payload = {
        review_id: review.review_id,
        digest: review.digest,
        expected_revision: task.revision,
      };
      const attempt = resolveIdempotencyKey(attemptRef.current, JSON.stringify(payload));
      attemptRef.current = attempt.next;
      const res = await getBridge().approveTask(task.task_id, payload, attempt.key);
      if (!res.ok) {
        const err = new ApiClientError(res.status, res.error);
        if (res.error.code === 'REVIEW_STALE') {
          setErrorText(
            '提交前确认已失效（页面、信息或档案在确认后发生变化，或确认已过期）。请重新核对最新内容后再确认。',
          );
          invalidateTaskQueries(qc, task.task_id);
        } else if (
          res.error.code === 'VERSION_CONFLICT' ||
          res.error.code === 'STATE_CONFLICT'
        ) {
          message.warning(describeApiError(err));
          invalidateTaskQueries(qc, task.task_id);
        } else {
          setErrorText(describeApiError(err));
        }
        return;
      }
      attemptRef.current = null;
      setChecked(false);
      message.success('授权已接受，系统正在提交并核验结果');
      invalidateTaskQueries(qc, task.task_id);
      restartTaskStream(task.task_id);
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      inFlightRef.current = false;
      setSubmitting(false);
    }
  };

  return (
    <div>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="授权说明"
        description="勾选并确认仅代表你同意提交当前确认版本。系统会再次核对页面内容，一致后只提交一次；如果无法确认提交结果，任务会进入待核验，不会自动重复提交。"
      />
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <Checkbox
          checked={checked}
          onChange={(event) => setChecked(event.target.checked)}
          disabled={submitting}
        >
          我已核对以上申请信息，确认授权提交当前版本（提交后不可撤回）
        </Checkbox>
        <Button
          onClick={async () => {
            const res = await getBridge().openTakeoverWindow(task.task_id);
            if (res.ok) message.info('已将填写好的招聘网页提到前台，你可以直接查看或微调');
            else message.error(describeApiError(new ApiClientError(res.status, res.error)));
          }}
        >
          查看浏览器中的表单
        </Button>
        <Button
          type="primary"
          onClick={() => void approve()}
          loading={submitting}
          disabled={!checked || submitting}
        >
          确认授权提交
        </Button>
      </div>
      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ marginTop: 12 }} />
      ) : null}
    </div>
  );
}

function ReviewPanel({
  task,
  review,
  loading,
  error,
  headline,
}: {
  task: TaskDetail;
  review: ReviewSnapshot | undefined;
  loading: boolean;
  error: unknown;
  headline: { title: string; company: string };
}) {
  if (loading && !review) {
    return (
      <div className="ag-panel">
        <div className="ag-panel-head">
          <h2 className="ag-panel-title">提交前确认清单</h2>
        </div>
        <div className="ag-panel-body">
          <Skeleton active paragraph={{ rows: 5 }} />
        </div>
      </div>
    );
  }
  if (!review) {
    return (
      <div className="ag-panel">
        <div className="ag-panel-head">
          <h2 className="ag-panel-title">提交前确认清单</h2>
        </div>
        <div className="ag-panel-body">
          <Alert
            type="warning"
            showIcon
            message="无法读取确认清单"
            description={error ? describeApiError(error) : '任务还没有生成确认清单，请刷新或查看任务详情。'}
          />
        </div>
      </div>
    );
  }

  const manifest = review.manifest ?? {};
  const fields = Array.isArray(manifest.fields)
    ? (manifest.fields as Array<Record<string, unknown>>)
    : [];
  const summaryItems = Array.isArray(manifest.review_summary)
    ? (manifest.review_summary as Array<Record<string, unknown>>)
    : [];
  const attachments = Array.isArray(manifest.attachments)
    ? (manifest.attachments as Array<Record<string, unknown>>)
    : [];
  const reviewAttachment =
    typeof manifest.review_attachment === 'string' ? manifest.review_attachment : '';
  const urlPath = typeof manifest.url_path === 'string' ? manifest.url_path : '';

  const fieldColumns: TableProps<Record<string, unknown>>['columns'] = [
    {
      title: '信息项',
      key: 'label',
      width: '28%',
      render: (_value, row) => {
        const rawName = text(row.name, '');
        const displayName = text(row.label, '') || fieldLabel(rawName);
        return (
          <div>
            <div className="ag-task-cell-title">{displayName}</div>
          </div>
        );
      },
    },
    {
      title: '必填',
      dataIndex: 'required',
      width: 70,
      render: (value) =>
        value === true ? (
          <Tag bordered={false} color="warning">
            必填
          </Tag>
        ) : (
          <span className="ag-muted">否</span>
        ),
    },
    {
      title: '填写状态',
      dataIndex: 'filled',
      width: 84,
      render: (value) =>
        value === true ? (
          <Tag bordered={false} color="success">
            已填写
          </Tag>
        ) : (
          <Tag bordered={false}>未填写</Tag>
        ),
    },
    {
      title: '页面显示内容',
      key: 'masked_preview',
      render: (_value, row) => (
        <span>{displayValue(text(row.masked_preview, ''))}</span>
      ),
    },
    {
      title: '附件',
      key: 'uploaded_filename',
      width: 150,
      render: (_value, row) =>
        row.uploaded_filename ? (
          <span className="ag-mono">{text(row.uploaded_filename)}</span>
        ) : (
          <span className="ag-muted">—</span>
        ),
    },
  ];

  const statusColor =
    review.status === 'approved' ? 'success' : review.status === 'invalid' ? 'error' : 'geekblue';
  const statusLabel =
    review.status === 'pending' ? '待确认' : review.status === 'approved' ? '已授权' : review.status === 'invalid' ? '已失效' : review.status;

  return (
    <div className="ag-panel">
      <div className="ag-panel-head">
        <h2 className="ag-panel-title">提交前确认清单</h2>
        <span className="ag-panel-meta">
          <Tag bordered={false} color={statusColor} style={{ marginInlineEnd: 0 }}>
            {statusLabel}
          </Tag>
        </span>
      </div>
      <div className="ag-panel-body">
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          message={`申请目标：${headline.company} · ${headline.title}`}
          description={
            <span>
              页面路径 <span className="ag-mono">{urlPath || '—'}</span> · 目标域名{' '}
              <span className="ag-mono">{review.target_origin}</span> · 确认有效期至{' '}
              {formatDateTime(review.expires_at)}
            </span>
          }
        />

        <div className="ag-manifest-section-title">需要填写的信息（{fields.length} 项）</div>
        <Table<Record<string, unknown>>
          size="small"
          rowKey={(_row, index) => String(index)}
          columns={fieldColumns}
          dataSource={fields}
          pagination={false}
          locale={{ emptyText: '确认清单暂无信息' }}
        />

        {summaryItems.length > 0 ? (
          <>
            <div className="ag-manifest-section-title">页面回显摘要（{summaryItems.length} 项）</div>
            <Table<Record<string, unknown>>
              size="small"
              rowKey={(_row, index) => `summary-${index}`}
              pagination={false}
              dataSource={summaryItems}
              columns={[
                { title: '信息项', dataIndex: 'field', render: (value) => fieldLabel(text(value)) },
                {
                  title: '页面显示内容',
                  key: 'masked_preview',
                  render: (_value, row) => (
                    <span>{displayValue(text(row.masked_preview, ''))}</span>
                  ),
                },
              ]}
            />
          </>
        ) : null}

        {reviewAttachment ? (
          <>
            <div className="ag-manifest-section-title">附件说明</div>
            <div className="ag-pre">{reviewAttachment}</div>
          </>
        ) : null}

        {attachments.length > 0 ? (
          <>
            <div className="ag-manifest-section-title">附件（{attachments.length} 项）</div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {attachments.map((att, index) => (
                <div className="ag-kv" key={`${text(att.ref)}-${index}`}>
                  <span className="k">{text(att.display_name)}</span>
                  <span className="v ag-mono">
                    {text(att.size_bytes)} B · {shortId(text(att.sha256), 20)}
                  </span>
                </div>
              ))}
            </div>
          </>
        ) : null}

        <details className="ag-event-raw" style={{ marginTop: 12 }}>
          <summary>查看完整确认清单</summary>
          <pre className="ag-pre">{JSON.stringify(manifest, null, 2)}</pre>
        </details>

        <div style={{ marginTop: 16, paddingTop: 14, borderTop: '1px solid var(--ag-border)' }}>
          <ApprovalControls task={task} review={review} />
        </div>
      </div>
    </div>
  );
}

function VerifyOnlyCard({ task }: { task: TaskDetail }) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [busy, setBusy] = useState<'verify' | 'succeeded' | 'retry' | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);
  const inFlightRef = useRef(false);

  const verify = async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setBusy('verify');
    setErrorText(null);
    try {
      const res = await getBridge().verifyTask(task.task_id, {
        expected_revision: task.revision,
      });
      if (!res.ok) {
        const err = new ApiClientError(res.status, res.error);
        if (res.error.code === 'VERSION_CONFLICT' || res.error.code === 'STATE_CONFLICT') {
          message.warning(describeApiError(err));
          invalidateTaskQueries(qc, task.task_id);
        } else {
          setErrorText(describeApiError(err));
        }
        return;
      }
      message.success('正在浏览器中打开原岗位网页供你核对（不会重复提交）');
      invalidateTaskQueries(qc, task.task_id);
      restartTaskStream(task.task_id);
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      inFlightRef.current = false;
      setBusy(null);
    }
  };

  const resolveManually = async (outcome: 'succeeded' | 'failed', autoRetry = false) => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setBusy(outcome === 'succeeded' ? 'succeeded' : 'retry');
    setErrorText(null);
    try {
      const res = await getBridge().verifyTask(task.task_id, {
        expected_revision: task.revision,
        manual_outcome: outcome,
      });
      if (!res.ok) {
        setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
        invalidateTaskQueries(qc, task.task_id);
        return;
      }
      if (outcome === 'failed' && autoRetry) {
        const retryRes = await getBridge().retryTask(task.task_id, {
          expected_revision: res.data.revision,
        });
        if (retryRes.ok) {
          message.success('已解除待核验，正在重新打开网页自动填表');
        } else {
          message.info('已解除待核验并转为失败状态，请点击「重试任务」重新投递');
        }
      } else {
        message.success('已确认投递成功并写入投递记录');
      }
      invalidateTaskQueries(qc, task.task_id);
      void qc.invalidateQueries({ queryKey: ['applications'] });
      restartTaskStream(task.task_id);
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      inFlightRef.current = false;
      setBusy(null);
    }
  };

  return (
    <div className="ag-panel">
      <div className="ag-panel-head">
        <h2 className="ag-panel-title">提交结果待核验</h2>
        <span className="ag-panel-meta">防止重复投递</span>
      </div>
      <div className="ag-panel-body">
        <Alert
          type="warning"
          showIcon
          message="之前已点击过提交，请核对官网状态后一键结束或重投"
          description="为防止同一岗位被重复提交，系统在未识别到明确成功页时会停在这里。点「打开原岗位网页核对」看一眼官网状态，然后直接点下面任一按钮即可解除等待（也可以直接在右侧聊天告诉 AI「确认已投递」或「没投上，帮我重投」）。"
          style={{ marginBottom: 12 }}
        />
        {errorText ? (
          <Alert type="error" showIcon message={errorText} style={{ marginBottom: 12 }} />
        ) : null}
        <Space wrap>
          <Button
            type="primary"
            loading={busy === 'verify'}
            disabled={busy !== null && busy !== 'verify'}
            onClick={() => void verify()}
          >
            打开原岗位网页核对
          </Button>
          <Popconfirm
            title="确认招聘网站上已收到这份申请？"
            description="确认后将直接标记为「投递成功」并记入已投递记录。"
            okText="确认已投递"
            cancelText="取消"
            onConfirm={() => void resolveManually('succeeded')}
          >
            <Button
              loading={busy === 'succeeded'}
              disabled={busy !== null && busy !== 'succeeded'}
            >
              我已确认投递成功
            </Button>
          </Popconfirm>
          <Popconfirm
            title="确认网站上未收到该申请并重新填表？"
            description="将立即解除待核验锁定，并重新开始自动填表。"
            okText="立即重新填表"
            cancelText="取消"
            onConfirm={() => void resolveManually('failed', true)}
          >
            <Button
              danger
              loading={busy === 'retry'}
              disabled={busy !== null && busy !== 'retry'}
            >
              未投递，直接重新填表
            </Button>
          </Popconfirm>
        </Space>
      </div>
    </div>
  );
}

function isManualTakeover(req: HumanRequest): boolean {
  return req.kind === 'login' || req.kind === 'captcha' || req.interaction === 'manual';
}

function inboxRowHint(item: {
  state: string;
  pending_requests: HumanRequest[];
}): string | null {
  const pending = item.pending_requests;
  if (pending.length > 0) {
    if (pending.some(isManualTakeover)) {
      return '需要你登录/安全验证/页面接管';
    }
    return `待补充 ${pending.length} 项信息`;
  }
  if (item.state === 'review') return '待核对确认清单';
  if (item.state === 'verifying') return '提交结果待核验';
  return null;
}

export function HumanReviewPage() {
  const qc = useQueryClient();
  const { message } = App.useApp();
  const { focusTaskId, setFocusTaskId } = useFocusTask();
  const inbox = useHumanInbox();
  const jobsMap = useJobsMap();
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const attentionTasks = inbox.data?.items ?? [];
  const totalPendingRequests = inbox.data?.total_pending_requests ?? 0;

  useEffect(() => {
    if (attentionTasks.length === 0) return;
    const focusedNeedsAttention = Boolean(focusTaskId) && attentionTasks.some(
      (task) => task.task_id === focusTaskId,
    );
    // Follow the task the user came from (e.g. opened from 任务详情) whenever it needs attention.
    if (focusedNeedsAttention && selectedId !== focusTaskId) {
      setSelectedId(focusTaskId);
      return;
    }
    const selectedStillNeedsAttention =
      selectedId !== null && attentionTasks.some((task) => task.task_id === selectedId);
    if (selectedStillNeedsAttention) return;
    const preferred =
      attentionTasks.find((task) => task.task_id === focusTaskId) ?? attentionTasks[0];
    setSelectedId(preferred.task_id);
    setFocusTaskId(preferred.task_id);
  }, [attentionTasks, selectedId, focusTaskId, setFocusTaskId]);

  const selectTask = (taskId: string) => {
    setSelectedId(taskId);
    setFocusTaskId(taskId);
  };

  const selectedTaskQuery = useTask(selectedId);
  const task = selectedTaskQuery.data;
  const requestsQuery = useTaskRequests(selectedId, 'all');
  const reviewEnabled = Boolean(
    selectedId && (task?.latest_review_id || task?.state === 'review'),
  );
  const reviewQuery = useTaskReview(selectedId, reviewEnabled);
  const stream = useTaskStream(selectedId);

  const job = task ? jobsMap.get(task.job_ref) : undefined;
  const headline = task ? jobHeadline(job, task.job_ref) : { title: '', company: '' };

  const requests = requestsQuery.data?.items ?? [];
  const pendingRequests = requests.filter((req) => req.status === 'pending');
  const resolvedRequests = requests.filter((req) => req.status !== 'pending');

  const quickStart = async () => {
    if (!task) return;
    try {
      const res = await getBridge().startTask(task.task_id, {
        expected_revision: task.revision,
      });
      if (res.ok) {
        message.success('已开始执行任务');
        restartTaskStream(task.task_id);
      } else {
        const err = new ApiClientError(res.status, res.error);
        if (res.error.code === 'VERSION_CONFLICT' || res.error.code === 'STATE_CONFLICT') {
          message.warning(describeApiError(err));
        } else {
          message.error(describeApiError(err));
        }
      }
    } catch (exc) {
      message.error(describeApiError(exc));
    }
    invalidateTaskQueries(qc, task.task_id);
  };

  const loadingOverview = inbox.isLoading && !inbox.data;

  return (
    <>
      <PageHeader
        title="人工介入与投递审核"
        subtitle="回答系统无法确定的必填信息，并选择是否以后复用；提交前请核对确认清单并明确授权。"
        actions={
          <Button
            icon={<ReloadOutlined />}
            onClick={() => {
              void inbox.refetch();
              void selectedTaskQuery.refetch();
              void requestsQuery.refetch();
              if (reviewEnabled) void reviewQuery.refetch();
            }}
            loading={inbox.isFetching && !loadingOverview}
          >
            刷新
          </Button>
        }
      />

      {loadingOverview ? (
        <div className="ag-panel">
          <div className="ag-panel-body">
            <Skeleton active paragraph={{ rows: 5 }} />
          </div>
        </div>
      ) : !selectedId && attentionTasks.length === 0 ? (
        <div className="ag-panel">
          <div className="ag-panel-body">
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description="当前没有需要人工介入或待审核的任务"
              style={{ padding: '36px 0' }}
            >
              <Button type="primary" onClick={() => navigate('tasks')}>
                前往投递任务中心
              </Button>
            </Empty>
          </div>
        </div>
      ) : (
        <div className="ag-review-grid">
          <div className="ag-panel ag-review-list">
            <div className="ag-panel-head">
              <h2 className="ag-panel-title">待处理任务</h2>
              <span className="ag-panel-meta">
                {attentionTasks.length} 项
                {totalPendingRequests > 0 ? ` · ${totalPendingRequests} 项请求待处理` : ''}
              </span>
            </div>
            <div className="ag-panel-body flush">
              {attentionTasks.length === 0 ? (
                <div className="ag-empty-inline">当前没有待处理任务，右侧显示最近关注任务的执行结果。</div>
              ) : (
                <div className="ag-list">
                  {attentionTasks.map((item) => {
                    const itemJob = jobsMap.get(item.job_ref);
                    const itemHeadline = jobHeadline(itemJob, item.job_ref);
                    const selected = item.task_id === selectedId;
                    const hint = inboxRowHint(item);
                    return (
                      <button
                        key={item.task_id}
                        type="button"
                        className={`ag-list-row${selected ? ' selected' : ''}`}
                        onClick={() => selectTask(item.task_id)}
                      >
                        <div className="ag-list-main">
                          <div className="ag-list-title">{itemHeadline.title}</div>
                          <div className="ag-list-sub">
                            {itemHeadline.company} · {formatRelative(item.updated_at)}
                            {hint ? ` · ${hint}` : ''}
                          </div>
                        </div>
                        <StateTag state={item.state} />
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </div>

          <div className="ag-section-stack">
            {!selectedId ? (
              <div className="ag-panel">
                <div className="ag-panel-body">
                  <div className="ag-empty-inline">请选择左侧任务，或前往投递任务中心创建新的投递任务。</div>
                </div>
              </div>
            ) : selectedTaskQuery.isLoading && !task ? (
              <div className="ag-panel">
                <div className="ag-panel-body">
                  <Skeleton active paragraph={{ rows: 4 }} />
                </div>
              </div>
            ) : !task ? (
              <div className="ag-panel">
                <div className="ag-panel-body">
                  <Alert
                    type="warning"
                    showIcon
                    message="无法加载任务"
                    description={
                      selectedTaskQuery.error
                        ? describeApiError(selectedTaskQuery.error)
                        : '任务不存在或已被移除'
                    }
                  />
                </div>
              </div>
            ) : (
              <>
                <div className="ag-panel">
                  <div className="ag-panel-body">
                    <div className="ag-selected-task-bar">
                      <div className="ag-selected-task-main">
                        <div className="ag-selected-task-title">{headline.title}</div>
                        <div className="ag-selected-task-sub">
                          {headline.company} · 任务 <span className="ag-mono">{task.task_id}</span> ·
                          版本 <span className="ag-mono">r{task.revision}</span> · 更新于{' '}
                          {formatDateTime(task.updated_at)}
                        </div>
                      </div>
                      <StateTag state={task.state} />
                      <Button
                        size="small"
                        icon={<ArrowRightOutlined />}
                        iconPosition="end"
                        onClick={() => navigate(`tasks/${task.task_id}`)}
                      >
                        任务详情
                      </Button>
                    </div>
                  </div>
                </div>

                {task.state === 'waiting_human' ? (
                  <div className="ag-panel">
                    <div className="ag-panel-head">
                      <h2 className="ag-panel-title">
                        {pendingRequests.some(isManualTakeover)
                          ? '人工接管与登录验证'
                          : '补充缺失信息'}
                      </h2>
                      <span className="ag-panel-meta">
                        {pendingRequests.length} 项待回答 · 全部回答后自动继续执行
                      </span>
                    </div>
                    <div className="ag-panel-body">
                      {requestsQuery.isLoading && !requestsQuery.data ? (
                        <Skeleton active paragraph={{ rows: 5 }} />
                      ) : pendingRequests.length === 0 ? (
                        <Alert
                          type="info"
                          showIcon
                          message="暂未获取到待回答请求"
                          description="任务处于等待人工状态但当前没有待回答请求，可能状态刚刚发生变化，请点击右上角刷新。"
                        />
                      ) : (
                        pendingRequests.map((req) =>
                          isManualTakeover(req) ? (
                            <TakeoverCard key={req.request_id} task={task} request={req} />
                          ) : (
                            <RequestAnswerCard key={req.request_id} task={task} request={req} />
                          ),
                        )
                      )}

                      {resolvedRequests.length > 0 ? (
                        <>
                          <div className="ag-manifest-section-title">已回答请求</div>
                          {resolvedRequests.map((req) => (
                            <div className="ag-request-row" key={req.request_id}>
                              <div style={{ minWidth: 0, flex: 1 }}>
                                <div className="ag-request-title">
                                  {req.field_label || fieldLabel(req.field_key)}
                                </div>
                                <div className="ag-request-meta">
                                  {req.field_label || fieldLabel(req.field_key)} · 处理于 {formatDateTime(req.resolved_at)}
                                  {req.remember_scope
                                    ? ` · 保存范围 ${
                                        REMEMBER_SCOPE_LABELS[req.remember_scope] ??
                                        req.remember_scope
                                      }`
                                    : ''}
                                </div>
                              </div>
                              <Tag bordered={false} color="success" style={{ marginInlineEnd: 0 }}>
                                {isManualTakeover(req) ? '已确认' : '已回答'}
                              </Tag>
                            </div>
                          ))}
                        </>
                      ) : null}
                    </div>
                  </div>
                ) : null}

                {task.state === 'review' ? (
                  <ReviewPanel
                    task={task}
                    review={reviewQuery.data}
                    loading={reviewQuery.isLoading}
                    error={reviewQuery.error}
                    headline={headline}
                  />
                ) : null}

                {task.state === 'verifying' ? <VerifyOnlyCard task={task} /> : null}

                {task.state === 'submitting' ? (
                  <div className="ag-panel">
                    <div className="ag-panel-body">
                      <Alert
                        type="info"
                        showIcon
                        message="提交中"
                        description="已收到你的授权，系统正在执行单次提交并核验结果，请稍候；此阶段不支持取消或重复提交。"
                      />
                    </div>
                  </div>
                ) : null}

                {task.state === 'succeeded' ? (
                  <div className="ag-panel">
                    <div className="ag-panel-body">
                      <Alert
                        type="success"
                        showIcon
                        message="提交结果已核验成功"
                        description="投递记录已生成，可在「投递记录」中查看回执与凭证；历史事件保留在任务详情中。"
                        action={
                          <Button size="small" onClick={() => navigate('applications')}>
                            查看投递记录
                          </Button>
                        }
                      />
                    </div>
                  </div>
                ) : null}

                {task.state === 'failed' ? (
                  <div className="ag-panel">
                    <div className="ag-panel-body">
                      <Alert
                        type="error"
                        showIcon
                        message="任务执行失败"
                        description={`错误码：${task.error_code ?? '未知'}。请查看事件时间线与任务详情；若存在提交意图或结果未知记录，系统禁止重试，只允许只读核验。`}
                      />
                    </div>
                  </div>
                ) : null}

                {task.state === 'queued' ? (
                  <div className="ag-panel">
                    <div className="ag-panel-body">
                      <Alert
                        type="info"
                        showIcon
                        message="任务已重新排队，等待继续执行"
                        description="确认资料已更新后开始执行；系统会重新查看页面并核对已填写内容。"
                        action={
                          <Button size="small" type="primary" onClick={() => void quickStart()}>
                            开始执行
                          </Button>
                        }
                      />
                    </div>
                  </div>
                ) : null}

                {(task.state === 'running' || task.state === 'paused' || task.state === 'cancelled') ? (
                  <div className="ag-panel">
                    <div className="ag-panel-body">
                      <Alert
                        type={task.state === 'paused' ? 'warning' : 'info'}
                        showIcon
                        message={
                          task.state === 'running'
                            ? '任务正在自动执行，可在下方或右侧查看执行进度'
                            : task.state === 'paused'
                              ? '任务已暂停，请前往任务详情继续执行或取消'
                              : '任务已取消，历史记录仍会保留'
                        }
                        description="完整执行记录与任务控制按钮位于任务详情。"
                      />
                    </div>
                  </div>
                ) : null}

                <div className="ag-panel">
                  <div className="ag-panel-head">
                    <h2 className="ag-panel-title">执行记录</h2>
                    <span className="ag-panel-meta">{stream.events.length} 条</span>
                  </div>
                  <div className="ag-panel-body flush" style={{ padding: '4px 14px 8px' }}>
                    <TaskEventTimeline
                      events={stream.events.slice(-8)}
                      compact
                      autoScroll
                      emptyText="暂无记录，连接建立后会显示任务进展"
                    />
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </>
  );
}
