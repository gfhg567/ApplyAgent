import { useEffect, useRef, useState } from 'react';
import { Alert, App, Button, Input, Popconfirm, Skeleton, Space } from 'antd';
import {
  DeleteOutlined,
  PlusOutlined,
  RobotOutlined,
  SendOutlined,
  SettingOutlined,
} from '@ant-design/icons';
import type {
  ChatConversation,
  ChatMessage,
  LLMSettings,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { MarkdownText } from '../components/MarkdownText';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { navigate } from '../state/route';
import { formatRelative } from '../utils/format';

const QUICK_PROMPTS = [
  '帮我盘点资料完整度，还缺哪些关键信息？',
  '我最近的投递任务进度怎么样？有哪些待我处理？',
  '帮我写一段自我介绍/自我评价',
  '帮我做一次求职复盘并给出下一步行动清单',
];

function describeModel(settings: LLMSettings | null): {
  ready: boolean;
  label: string;
  hint: string;
} {
  if (!settings || settings.mode === 'off') {
    return {
      ready: false,
      label: 'AI 未启用',
      hint: '请先到「模型设置」启用云端 API（推荐）并填写 API Key。',
    };
  }
  if (settings.mode === 'cloud') {
    return settings.cloud_ready
      ? { ready: true, label: `云端 API · ${settings.cloud_model}`, hint: '当前使用云端 API' }
      : {
          ready: false,
          label: '云端 API 未配置完成',
          hint: '请到「模型设置」填写云端 API Key 并测试连接。',
        };
  }
  if (settings.mode === 'local') {
    return settings.local_ready
      ? { ready: true, label: `本地模型 · ${settings.local_model}`, hint: '当前使用本地模型' }
      : {
          ready: false,
          label: '本地模型未配置完成',
          hint: '请到「模型设置」检查本地模型地址与模型名称。',
        };
  }
  const ready = settings.local_ready || settings.cloud_ready;
  return ready
    ? { ready: true, label: '本地优先 + 云端兜底', hint: '当前使用本地优先 + 云端兜底' }
    : {
        ready: false,
        label: '混合模式未配置模型',
        hint: '请到「模型设置」配置本地或云端模型。',
      };
}

export function ChatPage() {
  const { message } = App.useApp();
  const [conversations, setConversations] = useState<ChatConversation[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [loadingList, setLoadingList] = useState(true);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [llmLoading, setLlmLoading] = useState(true);
  const [llm, setLlm] = useState<LLMSettings | null>(null);
  const [sending, setSending] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const openSeqRef = useRef(0);
  const endRef = useRef<HTMLDivElement | null>(null);
  const model = describeModel(llm);

  const openConversation = async (id: string) => {
    setActiveId(id);
    setErrorText(null);
    const seq = ++openSeqRef.current;
    setLoadingMessages(true);
    try {
      const res = await getBridge().getChatConversation(id);
      if (seq !== openSeqRef.current) return;
      if (!res.ok) {
        setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
        setMessages([]);
        return;
      }
      setMessages(res.data.messages);
      setConversations((prev) =>
        prev.map((item) => (item.id === id ? { ...item, ...res.data.conversation } : item)),
      );
    } catch (exc) {
      if (seq === openSeqRef.current) setErrorText(describeApiError(exc));
    } finally {
      if (seq === openSeqRef.current) setLoadingMessages(false);
    }
  };

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const [convRes, llmRes] = await Promise.all([
          getBridge().listChatConversations({ limit: 30 }),
          getBridge().getLlmSettings(),
        ]);
        if (cancelled) return;
        setLlm(llmRes.ok ? llmRes.data : null);
        if (!convRes.ok) {
          setErrorText(describeApiError(new ApiClientError(convRes.status, convRes.error)));
          return;
        }
        setConversations(convRes.data.items);
        const first = convRes.data.items[0];
        if (first && !cancelled) {
          void openConversation(first.id);
        }
      } catch (exc) {
        if (!cancelled) setErrorText(describeApiError(exc));
      } finally {
        if (!cancelled) {
          setLoadingList(false);
          setLlmLoading(false);
        }
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const node = endRef.current;
    if (node && typeof node.scrollIntoView === 'function') {
      node.scrollIntoView({ behavior: 'smooth', block: 'end' });
    }
  }, [messages, sending]);

  const startNew = () => {
    openSeqRef.current += 1;
    setActiveId(null);
    setMessages([]);
    setErrorText(null);
    setInput('');
    setLoadingMessages(false);
  };

  const send = async () => {
    const content = input.trim();
    if (!content || sending || !model.ready) return;
    const tempId = `temp-${Date.now()}`;
    const nowIso = new Date().toISOString();
    setSending(true);
    setErrorText(null);
    setInput('');
    setMessages((prev) => [
      ...prev,
      {
        id: tempId,
        conversation_id: activeId ?? '',
        role: 'user',
        content,
        created_at: nowIso,
      },
    ]);
    try {
      const res = await getBridge().sendChatMessage({
        content,
        ...(activeId ? { conversation_id: activeId } : {}),
      });
      if (!res.ok) {
        setMessages((prev) => prev.filter((item) => item.id !== tempId));
        setInput(content);
        setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      const data = res.data;
      setActiveId(data.conversation.id);
      setMessages((prev) => [
        ...prev.filter((item) => item.id !== tempId),
        data.user_message,
        data.assistant_message,
      ]);
      setConversations((prev) => [
        data.conversation,
        ...prev.filter((item) => item.id !== data.conversation.id),
      ]);
    } catch (exc) {
      setMessages((prev) => prev.filter((item) => item.id !== tempId));
      setInput(content);
      setErrorText(describeApiError(exc));
    } finally {
      setSending(false);
    }
  };

  const removeConversation = async (id: string) => {
    try {
      const res = await getBridge().deleteChatConversation(id);
      if (!res.ok) {
        message.error(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      setConversations((prev) => prev.filter((item) => item.id !== id));
      if (activeId === id) {
        openSeqRef.current += 1;
        setActiveId(null);
        setMessages([]);
        setLoadingMessages(false);
      }
      message.success('对话已删除');
    } catch (exc) {
      message.error(describeApiError(exc));
    }
  };

  const activeConversation = conversations.find((item) => item.id === activeId);
  const threadTitle = activeConversation?.title || 'AI 助手';

  return (
    <>
      <PageHeader
        title="AI 助手"
        subtitle="和 AI 聊聊求职与网申（参考面灵体验）：结合你已确认的个人资料、AI 记忆与最近任务回答；私密/机密内容不会发送给模型。"
        actions={
          <Space>
            <Button icon={<PlusOutlined />} onClick={startNew}>
              新对话
            </Button>
            <Button icon={<SettingOutlined />} onClick={() => navigate('settings')}>
              模型设置
            </Button>
          </Space>
        }
      />

      {!llmLoading && !model.ready ? (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message={model.label}
          description={
            <div>
              {model.hint}
              <Button
                size="small"
                type="primary"
                style={{ marginLeft: 8 }}
                onClick={() => navigate('settings')}
              >
                去模型设置
              </Button>
            </div>
          }
        />
      ) : null}

      <div className="ag-chat-layout">
        <aside className="ag-panel ag-chat-sidebar">
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">对话记录</h2>
            <span className="ag-panel-meta">{conversations.length}</span>
          </div>
          <div className="ag-chat-conv-list">
            {loadingList ? (
              <Skeleton active paragraph={{ rows: 4 }} />
            ) : conversations.length === 0 ? (
              <div className="ag-hint">还没有对话，直接在右侧输入问题开始吧。</div>
            ) : (
              conversations.map((conv) => (
                <div
                  key={conv.id}
                  className={`ag-chat-conv-item${activeId === conv.id ? ' active' : ''}`}
                  role="button"
                  tabIndex={0}
                  onClick={() => void openConversation(conv.id)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter') void openConversation(conv.id);
                  }}
                >
                  <div className="ag-chat-conv-main">
                    <div className="ag-chat-conv-title">{conv.title || '新对话'}</div>
                    <div className="ag-chat-conv-meta">
                      {formatRelative(conv.updated_at)}
                      {conv.message_count ? ` · ${conv.message_count} 条` : ''}
                    </div>
                    {conv.last_message_preview ? (
                      <div className="ag-chat-conv-preview">{conv.last_message_preview}</div>
                    ) : null}
                  </div>
                  <Popconfirm
                    title="删除这个对话？"
                    description="删除后不可恢复。"
                    okText="删除"
                    cancelText="取消"
                    onConfirm={() => void removeConversation(conv.id)}
                  >
                    <Button
                      type="text"
                      size="small"
                      danger
                      icon={<DeleteOutlined />}
                      aria-label="删除对话"
                      onClick={(event) => event.stopPropagation()}
                    />
                  </Popconfirm>
                </div>
              ))
            )}
          </div>
        </aside>

        <section className="ag-panel ag-chat-main">
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">{threadTitle}</h2>
            <span className="ag-panel-meta">{llmLoading ? '检查模型…' : model.label}</span>
          </div>

          <div className="ag-chat-thread">
            {loadingMessages ? (
              <div style={{ padding: '24px 0' }}>
                <Skeleton active paragraph={{ rows: 5 }} />
              </div>
            ) : messages.length === 0 ? (
              <div className="ag-chat-welcome">
                <div className="ag-chat-welcome-icon">
                  <RobotOutlined />
                </div>
                <h3>你好，我是你的 AI 求职助手</h3>
                <p>
                  我会像求职顾问一样调用工具查询你的资料完整度、投递任务、投递清单与岗位匹配情况，帮你写文案、做复盘并给出下一步行动建议。私密/机密内容不会发给模型。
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
              </div>
            ) : (
              <>
                {messages.map((item) => (
                  <div key={item.id} className={`ag-chat-msg ${item.role}`}>
                    <div className="ag-chat-avatar">
                      {item.role === 'assistant' ? <RobotOutlined /> : '我'}
                    </div>
                    <div className="ag-chat-bubble">
                      {item.role === 'assistant' ? (
                        <MarkdownText text={item.content} />
                      ) : (
                        item.content
                      )}
                    </div>
                  </div>
                ))}
                {sending ? (
                  <div className="ag-chat-msg assistant">
                    <div className="ag-chat-avatar">
                      <RobotOutlined />
                    </div>
                    <div className="ag-chat-bubble ag-chat-typing">AI 正在思考…</div>
                  </div>
                ) : null}
              </>
            )}
            <div ref={endRef} />
          </div>

          {errorText ? (
            <Alert
              type="error"
              showIcon
              message={errorText}
              style={{ margin: '0 16px 10px' }}
            />
          ) : null}

          <div className="ag-chat-composer">
            <Input.TextArea
              value={input}
              onChange={(event) => setInput(event.target.value)}
              placeholder={
                model.ready
                  ? '输入你的问题，Enter 发送，Shift+Enter 换行…'
                  : '请先在「模型设置」配置 AI 模型…'
              }
              autoSize={{ minRows: 2, maxRows: 6 }}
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
                Enter 发送 · Shift+Enter 换行 · AI 仅供参考，不会自动修改资料或提交申请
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
        </section>
      </div>
    </>
  );
}
