import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input } from 'antd';
import {
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  RobotOutlined,
  SendOutlined,
  SettingOutlined,
} from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type {
  ChatMessage,
  HumanRequest,
  LLMSettings,
  TaskDetail,
} from '../../shared/protocol';
import { useFocusTask } from '../state/focusTask';
import { navigate } from '../state/route';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import {
  jobHeadline,
  useHealth,
  useJobsMap,
  useLlmSettings,
  useTask,
  useTaskChat,
  useTaskRequests,
  useTaskStreamAutoRefresh,
  useTasksOverview,
} from '../api/hooks';
import { StateTag } from './StateTag';
import { describeAgentStep } from '../utils/agentSteps';
import { formatClock, taskAttentionReason } from '../utils/format';
import { fieldLabel } from '../utils/display';

const QUICK_PROMPTS = [
  '帮我看看个人资料还缺什么？',
  '帮我写一段自我介绍/自我评价',
  '帮我分析当前任务为什么停下来了',
  '帮我写一段岗位申请理由',
];

interface FeedItem {
  key: string;
  at: string;
  kind: 'step' | 'user' | 'assistant';
  tone: string;
  text: string;
}

function describeModel(settings: LLMSettings | null | undefined): {
  ready: boolean;
  label: string;
  hint: string;
} {
  if (!settings || settings.mode === 'off') {
    return {
      ready: false,
      label: 'AI 未启用',
      hint: '请到「模型设置」启用云端 API（推荐）并填写 API Key。',
    };
  }
  if (settings.mode === 'cloud') {
    return settings.cloud_ready
      ? { ready: true, label: `云端 API · ${settings.cloud_model}`, hint: '' }
      : {
          ready: false,
          label: '云端 API 未配置完成',
          hint: '请到「模型设置」填写并测试云端 API Key。',
        };
  }
  if (settings.mode === 'local') {
    return settings.local_ready
      ? { ready: true, label: `本地模型 · ${settings.local_model}`, hint: '' }
      : {
          ready: false,
          label: '本地模型未配置完成',
          hint: '请到「模型设置」检查本地模型配置。',
        };
  }
  const ready = settings.local_ready || settings.cloud_ready;
  return ready
    ? { ready: true, label: '本地优先 + 云端兜底', hint: '' }
    : {
        ready: false,
        label: '混合模式未配置模型',
        hint: '请到「模型设置」配置本地或云端模型。',
      };
}

function mergeMessages(base: ChatMessage[], extra: ChatMessage[]): ChatMessage[] {
  const map = new Map<string, ChatMessage>();
  for (const item of base) map.set(item.id, item);
  for (const item of extra) {
    if (!map.has(item.id)) map.set(item.id, item);
  }
  return Array.from(map.values()).sort((a, b) =>
    String(a.created_at).localeCompare(String(b.created_at)),
  );
}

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

function PendingRequestCard({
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
  const isTakeover = request.kind === 'login' || request.kind === 'captcha';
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
      if (
        exc instanceof ApiClientError &&
        ['VERSION_CONFLICT', 'STATE_CONFLICT', 'RESOURCE_NOT_FOUND'].includes(
          exc.detail.code,
        )
      ) {
        onChanged();
      }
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
        if (
          exc instanceof ApiClientError &&
          ['VERSION_CONFLICT', 'STATE_CONFLICT', 'RESOURCE_NOT_FOUND'].includes(
            exc.detail.code,
          )
        ) {
          onChanged();
        }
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
              请在可见网页中完成登录或安全验证后点击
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

export function RightPanel({
  collapsed,
  onToggle,
}: {
  collapsed: boolean;
  onToggle: () => void;
}) {
  const { focusTaskId, setFocusTaskId } = useFocusTask();
  const health = useHealth();
  const overview = useTasksOverview();
  const jobsMap = useJobsMap();
  const taskQuery = useTask(focusTaskId);
  const taskChat = useTaskChat(focusTaskId);
  const pendingRequests = useTaskRequests(focusTaskId, 'pending');
  const stream = useTaskStreamAutoRefresh(focusTaskId);
  const llmQuery = useLlmSettings();
  const model = describeModel(llmQuery.data);
  const queryClient = useQueryClient();
  const refreshTaskQueries = () => {
    if (!focusTaskId) return;
    void queryClient.invalidateQueries({ queryKey: ['task', focusTaskId] });
    void queryClient.invalidateQueries({ queryKey: ['task-requests', focusTaskId] });
    void queryClient.invalidateQueries({ queryKey: ['task-chat', focusTaskId] });
    void queryClient.invalidateQueries({ queryKey: ['tasks'] });
    void queryClient.invalidateQueries({ queryKey: ['human-inbox'] });
  };

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [optimistic, setOptimistic] = useState<ChatMessage | null>(null);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  // Reset conversation when the focused task changes; in global mode load the latest
  // non-task chat thread so the right dock behaves like a persistent Codex/WorkBuddy chat.
  useEffect(() => {
    setInput('');
    setErrorText(null);
    setOptimistic(null);
    setConversationId(null);
    setMessages([]);
    if (focusTaskId) return;
    let cancelled = false;
    const load = async () => {
      try {
        const listRes = await getBridge().listChatConversations({ limit: 10 });
        if (cancelled || !listRes.ok) return;
        const latest = listRes.data.items.find((item) => !item.task_id);
        if (!latest) return;
        const detailRes = await getBridge().getChatConversation(latest.id);
        if (cancelled || !detailRes.ok) return;
        setConversationId(detailRes.data.conversation.id);
        setMessages(detailRes.data.messages);
      } catch {
        // Keep an empty chat if the history cannot be loaded.
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [focusTaskId]);

  useEffect(() => {
    if (!focusTaskId || !taskChat.data) return;
    setConversationId(taskChat.data.conversation?.id ?? null);
    setMessages((prev) => mergeMessages(taskChat.data?.messages ?? [], prev));
  }, [focusTaskId, taskChat.data]);

  // Clear a stale focused task id (e.g. local data reset) so the right dock falls back
  // to global AI chat instead of repeatedly hitting a missing task.
  useEffect(() => {
    if (!focusTaskId || !taskQuery.isError) return;
    const err = taskQuery.error;
    if (err instanceof ApiClientError && err.detail.code === 'RESOURCE_NOT_FOUND') {
      setFocusTaskId(null);
    }
  }, [focusTaskId, taskQuery.isError, taskQuery.error, setFocusTaskId]);

  const task = taskQuery.data;
  const job = task ? jobsMap.get(task.job_ref) : undefined;
  const headline = task ? jobHeadline(job, task.job_ref) : null;
  const recentTasks = (overview.data?.items ?? []).slice(0, 4);
  const pendingList = pendingRequests.data?.items ?? [];

  const items = useMemo<FeedItem[]>(() => {
    const stepMap = new Map<string, FeedItem>();
    if (focusTaskId) {
      for (const step of taskChat.data?.steps ?? []) {
        stepMap.set(step.id, {
          key: `step-${step.id}`,
          at: step.at,
          kind: 'step',
          tone: step.tone ?? '',
          text: step.text,
        });
      }
      for (const frame of stream.events) {
        const step = describeAgentStep(frame);
        stepMap.set(step.id, {
          key: `step-${step.id}`,
          at: step.at,
          kind: 'step',
          tone: step.tone ?? '',
          text: step.text,
        });
      }
    }
    const chatItems: FeedItem[] = messages.map((msg) => ({
      key: `msg-${msg.id}`,
      at: msg.created_at,
      kind: msg.role === 'user' ? 'user' : 'assistant',
      tone: '',
      text: msg.content,
    }));
    const optimisticItems: FeedItem[] = optimistic
      ? [
          {
            key: `opt-${optimistic.id}`,
            at: optimistic.created_at,
            kind: 'user',
            tone: '',
            text: optimistic.content,
          },
        ]
      : [];
    const all = [...Array.from(stepMap.values()), ...chatItems, ...optimisticItems];
    all.sort((a, b) => String(a.at).localeCompare(String(b.at)));
    return all.slice(-150);
  }, [focusTaskId, taskChat.data, stream.events, messages, optimistic]);

  useEffect(() => {
    const node = endRef.current;
    if (node && typeof node.scrollIntoView === 'function') {
      node.scrollIntoView({ block: 'end' });
    }
  }, [items.length, pendingList.length, focusTaskId, sending]);

  const send = async () => {
    const content = input.trim();
    if (!content || sending || !model.ready) return;
    setSending(true);
    setErrorText(null);
    setInput('');
    const tempId = `temp-${Date.now()}`;
    const temp: ChatMessage = {
      id: tempId,
      conversation_id: conversationId ?? '',
      role: 'user',
      content,
      created_at: new Date().toISOString(),
    };
    setOptimistic(temp);
    try {
      const res = await getBridge().sendChatMessage({
        content,
        ...(conversationId ? { conversation_id: conversationId } : {}),
        ...(focusTaskId ? { task_id: focusTaskId } : {}),
      });
      if (!res.ok) {
        setInput(content);
        setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      const data = res.data;
      setConversationId(data.conversation.id);
      setMessages((prev) => mergeMessages(prev, [data.user_message, data.assistant_message]));
    } catch (exc) {
      setInput(content);
      setErrorText(describeApiError(exc));
    } finally {
      setOptimistic(null);
      setSending(false);
    }
  };

  if (collapsed) {
    return (
      <aside className="ag-right-rail" aria-label="AI 助手面板（已收起）">
        <Button
          type="text"
          size="small"
          icon={<MenuUnfoldOutlined />}
          onClick={onToggle}
          aria-label="展开 AI 助手面板"
          title="展开 AI 助手面板"
        />
        <RobotOutlined style={{ color: 'var(--ag-text-3)' }} />
        <span
          className={`ag-dot ${health.isError ? 'err' : health.data ? 'ok' : 'busy'}`}
          title={health.isError ? '本地服务未连接' : '本地服务已连接'}
        />
      </aside>
    );
  }

  const subtitle = task && headline
    ? `${headline.company} · ${headline.title}`
    : model.ready
      ? model.label
      : '随时问我求职与网申问题';

  return (
    <aside className="ag-right" aria-label="AI 助手面板">
      <div className="ag-right-head">
        <div className="ag-right-head-main">
          <h2 className="ag-right-title">AI 助手</h2>
          <div className="ag-right-subtitle">{subtitle}</div>
        </div>
        <Button
          type="text"
          size="small"
          icon={<SettingOutlined />}
          onClick={() => navigate('settings')}
          aria-label="模型设置"
          title="模型设置"
        />
        <Button
          type="text"
          size="small"
          icon={<MenuFoldOutlined />}
          onClick={onToggle}
          aria-label="收起 AI 助手面板"
          title="收起 AI 助手面板"
        />
      </div>

      {focusTaskId && task ? (
        <div className="ag-agent-taskbar">
          <StateTag state={task.state} />
          <span className="ag-agent-taskbar-title">
            {headline?.title ?? task.job_ref}
            {task.error_code ? ` · ${task.error_code}` : ''}
          </span>
          <Button
            type="link"
            size="small"
            onClick={() => navigate(`tasks/${task.task_id}`)}
          >
            任务详情
          </Button>
        </div>
      ) : null}

      {!llmQuery.isLoading && !model.ready ? (
        <div className="ag-agent-llm-hint">
          <span>
            {model.label}：{model.hint}
            {focusTaskId ? ' Agent 仍会自动执行，实时动作正常显示。' : ''}
          </span>
          <Button size="small" type="link" onClick={() => navigate('settings')}>
            去设置
          </Button>
        </div>
      ) : null}

      <div className="ag-chat-thread ag-agent-feed">
        {items.length === 0 ? (
          !focusTaskId ? (
            <div className="ag-chat-welcome ag-agent-welcome">
              <div className="ag-chat-welcome-icon">
                <RobotOutlined />
              </div>
              <h3>有什么可以帮你？</h3>
              <p>
                我可以帮你看资料缺口、润色自我介绍、解释任务进度，也可以帮你准备岗位申请理由。
              </p>
              <div className="ag-chat-prompts">
                {QUICK_PROMPTS.map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    className="ag-chat-prompt"
                    onClick={() => setInput(prompt)}
                  >
                    {prompt}
                  </button>
                ))}
              </div>
              {recentTasks.length > 0 ? (
                <div className="ag-agent-recent">
                  <div className="ag-agent-recent-title">继续处理最近任务</div>
                  {recentTasks.slice(0, 3).map((item) => {
                    const itemHeadline = jobHeadline(
                      jobsMap.get(item.job_ref),
                      item.job_ref,
                    );
                    return (
                      <button
                        key={item.task_id}
                        type="button"
                        className="ag-agent-recent-btn"
                        onClick={() => {
                          setFocusTaskId(item.task_id);
                          navigate(`tasks/${item.task_id}`);
                        }}
                      >
                        <span className="ag-agent-recent-name">
                          {itemHeadline.company} · {itemHeadline.title}
                        </span>
                        <StateTag state={item.state} />
                      </button>
                    );
                  })}
                </div>
              ) : null}
              <Button size="small" onClick={() => navigate('chat')}>
                查看全部对话
              </Button>
            </div>
          ) : (
            <div className="ag-empty-inline">
              {taskQuery.isLoading
                ? '正在读取任务与 Agent 动作…'
                : '任务已打开，Agent 的每一步动作会实时显示在这里。'}
            </div>
          )
        ) : (
          items.map((item) =>
            item.kind === 'step' ? (
              <div key={item.key} className="ag-agent-step">
                <span className={`ag-agent-dot ${item.tone}`} />
                <span className="ag-agent-step-text">{item.text}</span>
                {item.at ? (
                  <span className="ag-agent-step-time">{formatClock(item.at)}</span>
                ) : null}
              </div>
            ) : (
              <div key={item.key} className={`ag-chat-msg ${item.kind}`}>
                <div className="ag-chat-avatar">
                  {item.kind === 'assistant' ? <RobotOutlined /> : '我'}
                </div>
                <div className="ag-chat-bubble">{item.text}</div>
              </div>
            ),
          )
        )}
        {focusTaskId && task && pendingList.length > 0 ? (
          <div className="ag-agent-requests">
            {pendingList.map((req) => (
              <PendingRequestCard
                key={req.request_id}
                task={task}
                request={req}
                onChanged={refreshTaskQueries}
              />
            ))}
          </div>
        ) : null}
        {sending ? (
          <div className="ag-chat-msg assistant">
            <div className="ag-chat-avatar">
              <RobotOutlined />
            </div>
            <div className="ag-chat-bubble ag-chat-typing">AI 正在思考…</div>
          </div>
        ) : null}
        <div ref={endRef} />
      </div>

      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ margin: '0 12px 8px' }} />
      ) : null}

      <div className="ag-chat-composer ag-agent-composer">
        <Input.TextArea
          value={input}
          onChange={(event) => setInput(event.target.value)}
          placeholder={
            model.ready
              ? focusTaskId
                ? '问问 AI 当前进度，例如「现在在干嘛？」…'
                : '输入你的问题，Enter 发送…'
              : '请先在「模型设置」配置 AI 模型…'
          }
          autoSize={{ minRows: 2, maxRows: 5 }}
          maxLength={4000}
          disabled={sending || !model.ready}
          onKeyDown={(event) => {
            if (
              event.key === 'Enter' &&
              !event.shiftKey &&
              !event.nativeEvent.isComposing
            ) {
              event.preventDefault();
              void send();
            }
          }}
          aria-label="输入给 AI 的消息"
        />
        <div className="ag-chat-composer-bar">
          <span className="ag-hint">
            {focusTaskId
              ? 'Enter 发送 · 实时显示 Agent 动作 · 登录/提交需本人确认'
              : 'Enter 发送 · Shift+Enter 换行'}
          </span>
          <Button
            type="primary"
            icon={<SendOutlined />}
            loading={sending}
            disabled={!input.trim() || sending || !model.ready}
            onClick={() => void send()}
          >
            发送
          </Button>
        </div>
      </div>

      <div className="ag-right-footer ag-agent-footer">
        {task ? (
          <span>
            {taskAttentionReason(task.state) ?? 'AI 会根据任务进度回答，不会自动修改资料或提交申请。'}
          </span>
        ) : (
          <span>AI 仅提供建议，不会自动修改资料或提交申请；最终提交必须经你确认。</span>
        )}
      </div>
    </aside>
  );
}
