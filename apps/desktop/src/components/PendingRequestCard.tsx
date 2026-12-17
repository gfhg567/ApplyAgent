import { useEffect, useState } from 'react';
import { Alert, Button, Checkbox, Input } from 'antd';
import type { HumanRequest, TaskDetail } from '../../shared/protocol';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { fieldLabel } from '../utils/display';

const REFRESHABLE_ERROR_CODES = [
  'VERSION_CONFLICT',
  'STATE_CONFLICT',
  'RESOURCE_NOT_FOUND',
];

const SENSITIVE_ANSWER_HINTS = [
  'password',
  '密码',
  '验证码',
  'captcha',
  '身份证',
  'id_number',
  '手机',
  '电话',
  'phone',
  '银行',
  '证件',
  'passport',
  'ssn',
];

function needsQueryRefresh(exc: unknown): boolean {
  return (
    exc instanceof ApiClientError &&
    REFRESHABLE_ERROR_CODES.includes(exc.detail.code)
  );
}

export function PendingRequestCard({
  task,
  request,
  onChanged,
}: {
  task: TaskDetail;
  request: HumanRequest;
  onChanged: () => void;
}) {
  const interaction =
    request.interaction ||
    (request.kind === 'login' || request.kind === 'captcha' ? 'manual' : 'text');
  const isTakeover =
    request.kind === 'login' || request.kind === 'captcha' || interaction === 'manual';
  const [text, setText] = useState(request.suggested_answer ?? '');
  const [onlyThisTask, setOnlyThisTask] = useState(false);
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sendingCode, setSendingCode] = useState(false);
  const [codeNotice, setCodeNotice] = useState<string | null>(null);
  const [cooldown, setCooldown] = useState(0);

  useEffect(() => {
    setText(request.suggested_answer ?? '');
    setCode('');
    setOnlyThisTask(false);
    setError(null);
  }, [request.request_id, request.suggested_answer]);

  useEffect(() => {
    setSendingCode(false);
    setCodeNotice(null);
    setCooldown(0);
  }, [request.request_id]);

  useEffect(() => {
    if (cooldown <= 0) return;
    const timer = window.setTimeout(() => {
      setCooldown((value) => Math.max(0, value - 1));
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [cooldown]);

  const run = async (action: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (exc) {
      if (needsQueryRefresh(exc)) onChanged();
      setError(describeApiError(exc));
    } finally {
      setBusy(false);
    }
  };

  const submitTakeover = () =>
    run(async () => {
      const res = await getBridge().continueTakeover(task.task_id, {
        expected_revision: task.revision,
      });
      if (!res.ok) throw new ApiClientError(res.status, res.error);
      onChanged();
    });

  const openBrowser = () => {
    void getBridge().openTakeoverWindow(task.task_id);
  };

  const canSendCode = Boolean(request.sms_controls?.can_send);

  const sendCode = () => {
    if (busy || sendingCode || cooldown > 0) return;
    setSendingCode(true);
    setError(null);
    setCodeNotice(null);
    void (async () => {
      try {
        const res = await getBridge().sendVerificationCode(task.task_id, {
          request_id: request.request_id,
          expected_revision: task.revision,
        });
        if (!res.ok) throw new ApiClientError(res.status, res.error);
        setCodeNotice(res.data.message || '验证码已发送，请查看手机短信后输入');
        setCooldown(60);
      } catch (exc) {
        if (needsQueryRefresh(exc)) onChanged();
        setError(describeApiError(exc));
      } finally {
        setSendingCode(false);
      }
    })();
  };

  const submitCode = () => {
    const trimmed = code.trim();
    if (!/^[A-Za-z0-9]{4,8}$/.test(trimmed)) {
      setError('请输入 4-8 位数字或字母验证码');
      return;
    }
    void run(async () => {
      const res = await getBridge().submitVerificationCode(task.task_id, {
        code: trimmed,
        request_id: request.request_id,
        expected_revision: task.revision,
      });
      if (!res.ok) throw new ApiClientError(res.status, res.error);
      setCode('');
      onChanged();
    });
  };

  const submitAnswer = () => {
    const trimmed = text.trim();
    if (!trimmed) {
      setError('请输入回答内容');
      return;
    }
    const meta = `${request.field_key} ${request.field_label}`.toLowerCase();
    const sensitive = SENSITIVE_ANSWER_HINTS.some((hint) => meta.includes(hint));
    void run(async () => {
      const key = `panel-${request.request_id}-${Date.now().toString(36)}`;
      const res = await getBridge().answerTask(
        task.task_id,
        {
          request_id: request.request_id,
          answer: trimmed,
          remember_scope: onlyThisTask ? 'task_only' : 'profile',
          sensitivity: sensitive ? 'private' : 'public',
          expected_revision: task.revision,
        },
        key,
      );
      if (!res.ok) throw new ApiClientError(res.status, res.error);
      if (res.data.state === 'queued') {
        const startRes = await getBridge().startTask(task.task_id, {
          expected_revision: res.data.revision,
        });
        if (!startRes.ok) {
          onChanged();
          throw new ApiClientError(startRes.status, startRes.error);
        }
      }
      setText('');
      onChanged();
    });
  };

  const title = request.kind === 'login'
    ? '需要你完成登录'
    : request.kind === 'captcha'
      ? interaction === 'sms_code'
        ? '需要短信验证码'
        : '需要完成安全验证'
      : isTakeover
        ? '需要你打开职位申请页面'
        : '需要你补充信息';
  const question = request.question || request.field_label || fieldLabel(request.field_key);

  return (
    <div className="ag-agent-req-card" data-request-id={request.request_id}>
      <div className="ag-agent-req-title">{title}</div>
      <div className="ag-agent-req-text">{question}</div>
      {isTakeover ? (
        interaction === 'sms_code' ? (
          <>
            <Input
              size="small"
              value={code}
              onChange={(event) => setCode(event.target.value)}
              placeholder="输入手机收到的短信验证码"
              maxLength={8}
              autoComplete="off"
              aria-label="短信验证码"
            />
            <div className="ag-agent-req-row">
              {canSendCode ? (
                <Button
                  size="small"
                  loading={sendingCode}
                  disabled={busy || sendingCode || cooldown > 0}
                  onClick={sendCode}
                >
                  {cooldown > 0 ? `重新发送 (${cooldown}s)` : '发送验证码'}
                </Button>
              ) : null}
              <Button
                type="primary"
                size="small"
                loading={busy}
                disabled={sendingCode}
                onClick={submitCode}
              >
                提交验证码
              </Button>
              <Button size="small" disabled={busy || sendingCode} onClick={submitTakeover}>
                我已完成
              </Button>
            </div>
            {codeNotice ? <div className="ag-agent-req-hint">{codeNotice}</div> : null}
            <div className="ag-agent-req-hint">
              验证码由你本人提供，仅用于本次页面填写，不会保存到记忆或日志
            </div>
          </>
        ) : (
          <>
            <div className="ag-agent-req-row">
              <Button size="small" disabled={busy} onClick={openBrowser}>
                打开页面
              </Button>
              <Button type="primary" size="small" loading={busy} onClick={submitTakeover}>
                我已完成
              </Button>
            </div>
            <div className="ag-agent-req-hint">
              {request.kind === 'login' || request.kind === 'captcha'
                ? '请在可见网页中完成登录或安全验证后点击'
                : '请在可见网页中按提示完成后点击'}
            </div>
          </>
        )
      ) : (
        <>
          <Input.TextArea
            value={text}
            onChange={(event) => setText(event.target.value)}
            placeholder="输入你的回答"
            autoSize={{ minRows: 2, maxRows: 4 }}
            maxLength={4000}
            aria-label={`回答 ${request.field_label || request.field_key}`}
          />
          <div className="ag-agent-req-row">
            <Checkbox
              checked={onlyThisTask}
              onChange={(event) => setOnlyThisTask(event.target.checked)}
            >
              仅本次投递，不要记住
            </Checkbox>
            <Button type="primary" size="small" loading={busy} onClick={submitAnswer}>
              提交回答
            </Button>
          </div>
          <div className="ag-agent-req-hint">
            默认自动记入 AI 记忆，后续投递遇到同类问题会复用
          </div>
        </>
      )}
      {error ? <Alert type="error" showIcon message={error} /> : null}
    </div>
  );
}
