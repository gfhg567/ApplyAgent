import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  App,
  Button,
  Checkbox,
  Empty,
  Input,
  Radio,
  Select,
  Skeleton,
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
  useJobsMap,
  useTask,
  useTaskRequests,
  useTaskReview,
  useTasksOverview,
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

const SCOPE_HINTS: Record<RememberScope, string> = {
  task_only: '仅用于当前任务，不写入长期记忆。',
  job_scope: '仅当前岗位（同一 job_ref）复用，不影响其他岗位。',
  profile: '写入长期记忆/档案，后续任务会自动复用该字段。',
};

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
  const [answer, setAnswer] = useState('');
  const [scope, setScope] = useState<RememberScope>('task_only');
  const [sensitivity, setSensitivity] = useState<SensitivityLevel>('public');
  const [submitting, setSubmitting] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const attemptRef = useRef<IdempotencyAttempt | null>(null);
  const inFlightRef = useRef(false);

  const submit = async () => {
    const trimmed = answer.trim();
    if (!trimmed || inFlightRef.current) return;
    inFlightRef.current = true;
    setSubmitting(true);
    setErrorText(null);
    try {
      const payload = {
        request_id: request.request_id,
        answer: trimmed,
        remember_scope: scope,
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
          message.success('回答已提交，Agent 已继续执行');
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
            {request.field_label || request.field_key}{' '}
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
            字段 {request.field_key} · 请求 {request.request_id} · 创建于{' '}
            {formatDateTime(request.created_at)}
          </div>
        </div>
      </div>

      <div className="ag-field-block" style={{ marginBottom: 12 }}>
        <label htmlFor={`answer-${request.request_id}`}>回答内容</label>
        <Input.TextArea
          id={`answer-${request.request_id}`}
          value={answer}
          onChange={(event) => setAnswer(event.target.value)}
          placeholder="请输入要填写到该字段的内容；Agent 填入后会强制回读验证"
          autoSize={{ minRows: 2, maxRows: 5 }}
          maxLength={4000}
        />
      </div>

      <div className="ag-inline-fields" style={{ marginBottom: 12 }}>
        <div className="ag-field-block">
          <label>记忆保存范围（显式选择）</label>
          <Radio.Group
            value={scope}
            onChange={(event) => setScope(event.target.value as RememberScope)}
            optionType="button"
            buttonStyle="solid"
            size="small"
          >
            <Radio.Button value="task_only">仅本次任务</Radio.Button>
            <Radio.Button value="job_scope">仅当前岗位</Radio.Button>
            <Radio.Button value="profile">长期保存</Radio.Button>
          </Radio.Group>
          <div className="ag-hint">{SCOPE_HINTS[scope]}</div>
        </div>
        <div className="ag-field-block" style={{ maxWidth: 230 }}>
          <label>敏感级别</label>
          <Select<SensitivityLevel>
            size="small"
            value={sensitivity}
            onChange={setSensitivity}
            options={[
              { value: 'public', label: '普通（明文展示）' },
              { value: 'private', label: '私密（加密保存并脱敏）' },
              { value: 'secret', label: '机密（加密保存并脱敏）' },
            ]}
          />
          <div className="ag-hint">私密/机密值进入加密私密库，页面仅显示脱敏占位。</div>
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
      message.info('已请求重新检查页面；若尚未完成登录/验证，任务会继续保持等待');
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
    : '需要你在浏览器登录窗口中用手机 App 扫码登录（推荐），或手动输入短信验证码/密码。请点击「打开/聚焦浏览器窗口」，由你本人完成后回到这里点击「我已完成，请继续」。系统不会读取、保存密码或验证码，也不会自动登录或绕过验证。';

  return (
    <div
      className="ag-answer-card"
      data-request-id={request.request_id}
      data-takeover-kind={request.kind}
    >
      <Alert
        type="warning"
        showIcon
        message={isCaptcha ? '需要你本人完成安全验证' : '需要你本人完成网站登录'}
        description={description}
        style={{ marginBottom: 12 }}
      />
      <div className="ag-answer-meta" style={{ marginBottom: 12 }}>
        字段 {request.field_key} · 请求 {request.request_id} · 创建于{' '}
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
        message="审核快照已失效"
        description="审核后页面、字段、档案或记忆发生了变化，当前快照不能再用于授权提交。请取消当前任务并重新创建投递以生成新的审核快照。"
      />
    );
  }

  if (review.status === 'approved') {
    return (
      <Alert
        type="info"
        showIcon
        message="该审核快照已获得授权"
        description="系统正在等待执行单次提交并核验结果，请勿重复授权。若任务长时间停留在待审核，可在任务详情查看实时事件。"
      />
    );
  }

  if (expired) {
    return (
      <Alert
        type="warning"
        showIcon
        message="审核快照已过期"
        description="超过有效期的审核快照无法授权提交。请取消当前任务并重新创建投递，重新生成审核清单。"
      />
    );
  }

  if (review.status !== 'pending') {
    return (
      <Alert
        type="info"
        showIcon
        message={`当前审核快照状态：${review.status}`}
        description="该快照不可再次授权提交；如需确认结果请使用任务核验入口。"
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
            '审核快照已失效（页面、字段或记忆在审核后发生变化，或快照已过期）。请重新核对最新审核内容后再确认。',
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
        description="勾选并确认仅代表你同意提交当前审核版本。系统会重新回读页面并在核对一致后执行单次提交；若提交结果不确定，任务将进入待核验且不会自动重提。"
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
          <h2 className="ag-panel-title">审核清单（脱敏）</h2>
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
          <h2 className="ag-panel-title">审核清单（脱敏）</h2>
        </div>
        <div className="ag-panel-body">
          <Alert
            type="warning"
            showIcon
            message="无法读取审核快照"
            description={error ? describeApiError(error) : '任务尚未生成审核快照，请刷新或查看任务详情。'}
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
      title: '字段',
      key: 'label',
      width: '28%',
      render: (_value, row) => (
        <div>
          <div className="ag-task-cell-title">{text(row.label, text(row.name))}</div>
          <div className="ag-task-cell-id">{text(row.name)}</div>
        </div>
      ),
    },
    {
      title: '控件',
      dataIndex: 'role',
      width: 96,
      render: (value) => <Tag bordered={false}>{text(value)}</Tag>,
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
      title: '填写',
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
      title: '脱敏回读',
      key: 'masked_preview',
      render: (_value, row) => (
        <span className="ag-mono">{text(row.masked_preview)}</span>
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

  return (
    <div className="ag-panel">
      <div className="ag-panel-head">
        <h2 className="ag-panel-title">审核清单（脱敏）</h2>
        <span className="ag-panel-meta">
          <Tag bordered={false} color={statusColor} style={{ marginInlineEnd: 0 }}>
            {review.status}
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
              <span className="ag-mono">{review.target_origin}</span> · 审核版本{' '}
              <span className="ag-mono">{review.review_id}</span> · 内容摘要{' '}
              <span className="ag-mono">{shortId(review.digest, 18)}</span> · 过期时间{' '}
              {formatDateTime(review.expires_at)}
            </span>
          }
        />

        <div className="ag-manifest-section-title">表单字段（{fields.length} 项）</div>
        <Table<Record<string, unknown>>
          size="small"
          rowKey={(_row, index) => String(index)}
          columns={fieldColumns}
          dataSource={fields}
          pagination={false}
          locale={{ emptyText: '审核清单未包含字段信息' }}
        />

        {summaryItems.length > 0 ? (
          <>
            <div className="ag-manifest-section-title">服务端回显摘要（{summaryItems.length} 项）</div>
            <Table<Record<string, unknown>>
              size="small"
              rowKey={(_row, index) => `summary-${index}`}
              pagination={false}
              dataSource={summaryItems}
              columns={[
                { title: '字段', dataIndex: 'field', render: (value) => text(value) },
                {
                  title: '脱敏回显',
                  key: 'masked_preview',
                  render: (_value, row) => (
                    <span className="ag-mono">{text(row.masked_preview)}</span>
                  ),
                },
              ]}
            />
          </>
        ) : null}

        {reviewAttachment ? (
          <>
            <div className="ag-manifest-section-title">审核页附件文案</div>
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
          <summary>查看原始脱敏清单 JSON</summary>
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
  const [submitting, setSubmitting] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const inFlightRef = useRef(false);

  const verify = async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setSubmitting(true);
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
      message.success('已触发只读核验（不会重复提交）');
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
    <div className="ag-panel">
      <div className="ag-panel-head">
        <h2 className="ag-panel-title">提交结果待核验</h2>
        <span className="ag-panel-meta">不会自动重提</span>
      </div>
      <div className="ag-panel-body">
        <Alert
          type="warning"
          showIcon
          message="提交结果未知，系统已进入待核验状态"
          description="提交过程中连接中断或响应丢失时，不能假设提交失败，也禁止自动再次提交。请先通过只读核验检查回执页或申请记录；核验只会读取页面状态，不会触发新的提交。"
          style={{ marginBottom: 12 }}
        />
        {errorText ? (
          <Alert type="error" showIcon message={errorText} style={{ marginBottom: 12 }} />
        ) : null}
        <Button type="primary" loading={submitting} disabled={submitting} onClick={() => void verify()}>
          只读核验（不会重复提交）
        </Button>
      </div>
    </div>
  );
}

export function HumanReviewPage() {
  const qc = useQueryClient();
  const { message } = App.useApp();
  const { focusTaskId, setFocusTaskId } = useFocusTask();
  const overview = useTasksOverview();
  const jobsMap = useJobsMap();
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const attentionTasks = useMemo(
    () =>
      (overview.data?.items ?? []).filter((t) =>
        ['waiting_human', 'review', 'verifying'].includes(t.state),
      ),
    [overview.data],
  );

  useEffect(() => {
    if (selectedId !== null || attentionTasks.length === 0) return;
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

  const loadingOverview = overview.isLoading && !overview.data;

  return (
    <>
      <PageHeader
        title="人工介入与投递审核"
        subtitle="回答 Agent 无法确定的必填信息并显式选择记忆范围；提交前核对脱敏审核清单并明确授权。"
        actions={
          <Button
            icon={<ReloadOutlined />}
            onClick={() => {
              void overview.refetch();
              void selectedTaskQuery.refetch();
              void requestsQuery.refetch();
              if (reviewEnabled) void reviewQuery.refetch();
            }}
            loading={overview.isFetching && !loadingOverview}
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
              <span className="ag-panel-meta">{attentionTasks.length} 项</span>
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
                        {pendingRequests.some(
                          (req) => req.kind === 'login' || req.kind === 'captcha',
                        )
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
                          req.kind === 'login' || req.kind === 'captcha' ? (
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
                                  {req.field_label || req.field_key}
                                </div>
                                <div className="ag-request-meta">
                                  字段 {req.field_key} · 处理于 {formatDateTime(req.resolved_at)}
                                  {req.remember_scope
                                    ? ` · 记忆范围 ${
                                        REMEMBER_SCOPE_LABELS[req.remember_scope] ??
                                        req.remember_scope
                                      }`
                                    : ''}
                                </div>
                              </div>
                              <Tag bordered={false} color="success" style={{ marginInlineEnd: 0 }}>
                                {req.kind === 'login' || req.kind === 'captcha' ? '已确认' : '已回答'}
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
                        description="确认资料已更新后开始执行；Agent 会重新感知页面并比对已填写字段。"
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
                            ? 'Agent 正在执行，可在下方或右侧查看最近事件'
                            : task.state === 'paused'
                              ? '任务已暂停，请前往任务详情继续执行或取消'
                              : '任务已取消，历史记录仍会保留'
                        }
                        description="完整事件时间线与任务控制按钮位于任务详情。"
                      />
                    </div>
                  </div>
                ) : null}

                <div className="ag-panel">
                  <div className="ag-panel-head">
                    <h2 className="ag-panel-title">最近事件</h2>
                    <span className="ag-panel-meta">
                      {stream.events.length} 条 · 游标 #{stream.lastEventId || '—'}
                    </span>
                  </div>
                  <div className="ag-panel-body flush" style={{ padding: '4px 14px 8px' }}>
                    <TaskEventTimeline
                      events={stream.events.slice(-8)}
                      compact
                      autoScroll
                      emptyText="暂无事件，连接建立后会显示任务进展"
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
