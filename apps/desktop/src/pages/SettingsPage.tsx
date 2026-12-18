import { useEffect, useState } from 'react';
import { Alert, App, Button, Checkbox, Input, Popconfirm, Radio, Skeleton, Space, Tag } from 'antd';
import { ApiOutlined, SaveOutlined } from '@ant-design/icons';
import type {
  AuthorizedSite,
  LLMConnectionTestResult,
  LLMMode,
  LLMSettings,
  LLMSettingsUpdateInput,
  LLMTarget,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { formatDateTime } from '../utils/format';

interface FormState {
  mode: LLMMode;
  localBaseUrl: string;
  localModel: string;
  cloudBaseUrl: string;
  cloudModel: string;
  cloudApiKey: string;
  clearCloudKey: boolean;
}

const DEFAULT_FORM: FormState = {
  mode: 'off',
  localBaseUrl: 'http://127.0.0.1:11434/v1',
  localModel: 'qwen3.5:9b',
  cloudBaseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  cloudModel: 'qwen-plus',
  cloudApiKey: '',
  clearCloudKey: false,
};

const MODE_OPTIONS: Array<{ value: LLMMode; label: string; desc: string }> = [
  { value: 'off', label: '未启用', desc: '只使用固定规则填表，不调用任何大模型' },
  { value: 'local', label: '本地模型', desc: 'Ollama / LM Studio，免费离线，资料不出本机' },
  { value: 'cloud', label: '云端 API', desc: '千问等云端大模型服务，推理更强' },
  { value: 'hybrid', label: '本地优先 + 云端兜底', desc: '日常走本地；本地失败或不确定时再调云端' },
];

const CLOUD_PRESETS: Array<{
  key: string;
  label: string;
  shortLabel: string;
  baseUrl: string;
  model: string;
  consoleUrl: string;
}> = [
  {
    key: 'qwen',
    label: '通义千问（推荐）',
    shortLabel: '通义千问',
    baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    model: 'qwen-plus',
    consoleUrl: 'https://bailian.console.aliyun.com/',
  },
  {
    key: 'deepseek',
    label: 'DeepSeek',
    shortLabel: 'DeepSeek',
    baseUrl: 'https://api.deepseek.com/v1',
    model: 'deepseek-chat',
    consoleUrl: 'https://platform.deepseek.com/api_keys',
  },
  {
    key: 'zhipu',
    label: '智谱 GLM',
    shortLabel: '智谱',
    baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
    model: 'glm-4-flash',
    consoleUrl: 'https://open.bigmodel.cn/usercenter/apikeys',
  },
];

const OLLAMA_DOWNLOAD_URL = 'https://ollama.com/download';

function activeModelLabel(settings: LLMSettings): string {
  if (settings.mode === 'cloud') return `云端 API · ${settings.cloud_model}`;
  if (settings.mode === 'local') return `本地模型 · ${settings.local_model}`;
  if (settings.mode === 'hybrid') {
    if (settings.cloud_ready && settings.local_ready) {
      return `本地优先 + 云端兜底（${settings.local_model} / ${settings.cloud_model}）`;
    }
    if (settings.cloud_ready) return `云端 API · ${settings.cloud_model}`;
    return `本地模型 · ${settings.local_model}`;
  }
  return '未启用';
}

function describeSavedStatus(settings: LLMSettings): {
  type: 'success' | 'warning' | 'info';
  title: string;
  desc: string;
} {
  if (settings.mode === 'off') {
    return {
      type: 'warning',
      title: '尚未启用 AI 模型',
      desc:
        '当前仅使用固定规则填表；启用云端 API 后可自动识别任意网站字段、匹配下拉选项，并为开放题草拟答案交你确认。',
    };
  }
  if (!settings.ready) {
    return {
      type: 'warning',
      title: 'AI 模型配置还不完整',
      desc: '请检查接口地址与模型名称；使用云端 API 时还需要填写并保存 API Key。',
    };
  }
  const label = activeModelLabel(settings);
  const expectedTarget = settings.mode === 'cloud' ? 'cloud' : settings.mode === 'local' ? 'local' : null;
  const lastTest = settings.last_test;
  const usableTest =
    lastTest && (expectedTarget === null || lastTest.target === expectedTarget) ? lastTest : null;
  if (usableTest?.ok) {
    return {
      type: 'success',
      title: `AI 模型已就绪：${label}`,
      desc: `上次真实连接测试通过（${formatDateTime(lastTest!.tested_at)}）：${usableTest.message}。修改接口地址、模型或 API Key 后需要重新保存并测试。`,
    };
  }
  if (usableTest && !usableTest.ok) {
    return {
      type: 'warning',
      title: `AI 模型已保存，但上次连接测试失败：${label}`,
      desc: `${usableTest.message}（${formatDateTime(lastTest!.tested_at)}）。请检查网络、API Key、模型名称或账户余额后重新测试。`,
    };
  }
  return {
    type: 'info',
    title: `AI 模型配置已保存：${label}`,
    desc: '尚未对已保存的配置发起真实模型测试。请点击下方「测试连接」确认真实可调用；未通过测试前不会声称模型可用。',
  };
}

function toForm(settings: LLMSettings): FormState {
  return {
    mode: settings.mode,
    localBaseUrl: settings.local_base_url,
    localModel: settings.local_model,
    cloudBaseUrl: settings.cloud_base_url,
    cloudModel: settings.cloud_model,
    cloudApiKey: '',
    clearCloudKey: false,
  };
}

function failedResult(target: LLMTarget, message: string): LLMConnectionTestResult {
  return { ok: false, target, provider_name: '', model: '', message, latency_ms: 0 };
}

function TestResult({ result }: { result: LLMConnectionTestResult }) {
  return (
    <Alert
      type={result.ok ? 'success' : 'error'}
      showIcon
      style={{ marginTop: 10 }}
      message={result.ok ? `连接成功（${result.latency_ms} ms）` : '连接失败'}
      description={result.message}
    />
  );
}

export function SettingsPage() {
  const { message } = App.useApp();
  const [settings, setSettings] = useState<LLMSettings | null>(null);
  const [form, setForm] = useState<FormState>(DEFAULT_FORM);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState<LLMTarget | null>(null);
  const [testResults, setTestResults] = useState<Partial<Record<LLMTarget, LLMConnectionTestResult>>>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  const [sites, setSites] = useState<AuthorizedSite[]>([]);
  const [sitesLoading, setSitesLoading] = useState(true);
  const [sitesError, setSitesError] = useState<string | null>(null);
  const [revokingOrigin, setRevokingOrigin] = useState<string | null>(null);

  const loadSites = async () => {
    setSitesLoading(true);
    setSitesError(null);
    try {
      const res = await getBridge().getAuthorizedSites();
      if (!res.ok) {
        setSitesError(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      setSites(res.data.items);
    } catch (exc) {
      setSitesError(describeApiError(exc));
    } finally {
      setSitesLoading(false);
    }
  };

  const revokeSite = async (origin: string) => {
    if (revokingOrigin) return;
    setRevokingOrigin(origin);
    try {
      const res = await getBridge().revokeAuthorizedSite(origin);
      if (!res.ok) {
        message.error(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      message.success('已撤销该网站授权');
      await loadSites();
    } catch (exc) {
      message.error(describeApiError(exc));
    } finally {
      setRevokingOrigin(null);
    }
  };

  const load = async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const res = await getBridge().getLlmSettings();
      if (!res.ok) {
        setLoadError(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      setSettings(res.data);
      setForm(toForm(res.data));
    } catch (exc) {
      setLoadError(describeApiError(exc));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    void loadSites();
  }, []);

  const update = <K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }));
    setTestResults({});
    setSaveError(null);
  };

  const buildUpdateInput = (): LLMSettingsUpdateInput => {
    const input: LLMSettingsUpdateInput = {
      mode: form.mode,
      local_base_url: form.localBaseUrl.trim(),
      local_model: form.localModel.trim(),
      cloud_base_url: form.cloudBaseUrl.trim(),
      cloud_model: form.cloudModel.trim(),
      clear_cloud_api_key: form.clearCloudKey,
    };
    const key = form.cloudApiKey.trim();
    if (key) input.cloud_api_key = key;
    return input;
  };

  const openExternal = async (url: string) => {
    try {
      const res = await getBridge().openExternalLink(url);
      if (!res.ok) throw new ApiClientError(res.status, res.error);
    } catch (exc) {
      message.error(describeApiError(exc));
    }
  };

  const refreshSavedStatus = async () => {
    try {
      const res = await getBridge().getLlmSettings();
      if (res.ok) setSettings(res.data);
    } catch {
      // Status refresh is best-effort; the test result itself is already displayed.
    }
  };

  const save = async (): Promise<boolean> => {
    if (saving) return false;
    setSaving(true);
    setSaveError(null);
    try {
      const res = await getBridge().updateLlmSettings(buildUpdateInput());
      if (!res.ok) {
        setSaveError(describeApiError(new ApiClientError(res.status, res.error)));
        return false;
      }
      setSettings(res.data);
      setForm(toForm(res.data));
      message.success('模型设置已保存');
      return true;
    } catch (exc) {
      setSaveError(describeApiError(exc));
      return false;
    } finally {
      setSaving(false);
    }
  };

  const test = async (target: LLMTarget) => {
    if (testing) return;
    setTesting(target);
    setTestResults((prev) => ({ ...prev, [target]: undefined }));
    try {
      const res = await getBridge().testLlmConnection(
        target === 'local'
          ? {
              target,
              base_url: form.localBaseUrl.trim(),
              model: form.localModel.trim(),
            }
          : {
              target,
              base_url: form.cloudBaseUrl.trim(),
              model: form.cloudModel.trim(),
              ...(form.cloudApiKey.trim() ? { api_key: form.cloudApiKey.trim() } : {}),
            },
      );
      const result = res.ok
        ? res.data
        : failedResult(
            target,
            describeApiError(new ApiClientError(res.status, res.error)),
          );
      setTestResults((prev) => ({ ...prev, [target]: result }));
    } catch (exc) {
      setTestResults((prev) => ({
        ...prev,
        [target]: failedResult(target, describeApiError(exc)),
      }));
    } finally {
      setTesting(null);
      void refreshSavedStatus();
    }
  };

  const saveAndTest = async (target: LLMTarget) => {
    if (saving || testing) return;
    const saved = await save();
    if (!saved) return;
    await test(target);
  };

  const applyCloudPreset = (preset: (typeof CLOUD_PRESETS)[number]) => {
    setForm((prev) => ({
      ...prev,
      cloudBaseUrl: preset.baseUrl,
      cloudModel: preset.model,
    }));
    setTestResults((prev) => ({ ...prev, cloud: undefined }));
    setSaveError(null);
  };

  const activePreset =
    CLOUD_PRESETS.find(
      (preset) =>
        preset.baseUrl === form.cloudBaseUrl.trim() && preset.model === form.cloudModel.trim(),
    ) ?? CLOUD_PRESETS[0];

  const hasCloudKey = Boolean(settings?.has_cloud_api_key) && !form.clearCloudKey;

  return (
    <>
      <PageHeader
        title="模型设置"
        subtitle="选择让 AI 使用本地千问模型、云端 API，或本地优先 + 云端兜底；API Key 只保存在本机加密存储中。"
        actions={
          <Button
            type="primary"
            icon={<SaveOutlined />}
            loading={saving}
            disabled={loading || !settings}
            onClick={() => void save()}
          >
            保存设置
          </Button>
        }
      />

      {loading ? (
        <div className="ag-panel">
          <div className="ag-panel-body">
            <Skeleton active paragraph={{ rows: 5 }} />
          </div>
        </div>
      ) : loadError ? (
        <Alert
          type="error"
          showIcon
          message="无法读取模型设置"
          description={loadError}
          action={<Button size="small" onClick={() => void load()}>重试</Button>}
        />
      ) : (
        <>
          {saveError ? (
            <Alert
              type="error"
              showIcon
              message="保存失败"
              description={saveError}
              style={{ marginBottom: 14 }}
            />
          ) : null}

          {settings ? (
            <div className="ag-panel" style={{ marginBottom: 14 }}>
              <div className="ag-panel-head">
                <h2 className="ag-panel-title">AI 配置引导</h2>
                <Tag
                  bordered={false}
                  color={
                    settings.ready
                      ? settings.last_test?.ok
                        ? 'success'
                        : 'warning'
                      : 'default'
                  }
                >
                  {settings.ready
                    ? settings.last_test
                      ? settings.last_test.ok
                        ? '已保存 · 真实连接已通过'
                        : '已保存 · 上次测试失败'
                      : '已保存 · 待测试真实连接'
                    : '尚未就绪'}
                </Tag>
              </div>
              <div className="ag-panel-body">
                {(() => {
                  const status = describeSavedStatus(settings);
                  return (
                    <Alert
                      type={status.type}
                      showIcon
                      style={{ marginBottom: 12 }}
                      message={status.title}
                      description={status.desc}
                    />
                  );
                })()}
                <div className="ag-hint" style={{ lineHeight: 1.9 }}>
                  <strong>三步完成配置：</strong>
                  <br />
                  1. 选择「使用方式」：真实招聘网站建议选择「云端 API」，识别字段、匹配下拉选项和开放题草稿更稳定。
                  <br />
                  2. 在模型服务商控制台创建 API Key；点击下方常用服务按钮可一键填入接口地址和模型（也可手动填写兼容服务）。
                  <br />
                  3. 粘贴 API Key 后点击「测试连接」确认真实请求可用，再点击「保存设置」；也可以直接点击「保存并测试连接」。
                </div>
              </div>
            </div>
          ) : null}

          <div className="ag-panel" style={{ marginBottom: 14 }}>
            <div className="ag-panel-head">
              <h2 className="ag-panel-title">使用方式</h2>
              <span className="ag-panel-meta">当前：{MODE_OPTIONS.find((m) => m.value === form.mode)?.label}</span>
            </div>
            <div className="ag-panel-body">
              <Radio.Group
                value={form.mode}
                onChange={(event) => update('mode', event.target.value as LLMMode)}
                style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}
              >
                {MODE_OPTIONS.map((option) => (
                  <Radio key={option.value} value={option.value} style={{ marginInlineEnd: 0 }}>
                    <span style={{ display: 'inline-block' }}>
                      <strong>{option.label}</strong>
                      <span className="ag-muted" style={{ marginLeft: 6, fontSize: 12 }}>
                        {option.desc}
                      </span>
                    </span>
                  </Radio>
                ))}
              </Radio.Group>
              <div className="ag-hint" style={{ marginTop: 10 }}>
                真实招聘网站建议使用「云端 API」（如千问）：可自动识别任意网站字段、匹配下拉选项、翻页，并为开放题草拟答案交由你确认。没有填写云端 API Key 时，混合模式会自动只用本地模型；如果本地模型不可用，任务会退回固定规则并提示你补充信息。
              </div>
            </div>
          </div>

          <div className="ag-inline-fields" style={{ alignItems: 'stretch', gap: 14 }}>
            <div className="ag-panel" style={{ flex: 1 }}>
              <div className="ag-panel-head">
                <h2 className="ag-panel-title">本地模型（Ollama / LM Studio）</h2>
                <Tag bordered={false} color="green">免费 · 离线</Tag>
              </div>
              <div className="ag-panel-body">
                <div className="ag-field-block" style={{ marginBottom: 10 }}>
                  <label htmlFor="llm-local-url">接口地址</label>
                  <Input
                    id="llm-local-url"
                    value={form.localBaseUrl}
                    onChange={(event) => update('localBaseUrl', event.target.value)}
                    placeholder="http://127.0.0.1:11434/v1"
                  />
                </div>
                <div className="ag-field-block" style={{ marginBottom: 10 }}>
                  <label htmlFor="llm-local-model">模型名称</label>
                  <Input
                    id="llm-local-model"
                    value={form.localModel}
                    onChange={(event) => update('localModel', event.target.value)}
                    placeholder="qwen3.5:9b"
                  />
                </div>
                <div className="ag-hint">
                  先在电脑上安装 Ollama 并拉取模型，例如在终端执行 <code>ollama pull qwen3.5:9b</code>（模型名以你本机 Ollama 实际可用的为准）；Ollama 默认会监听 11434 端口。
                </div>
                <Space wrap style={{ marginTop: 12 }}>
                  <Button
                    icon={<ApiOutlined />}
                    loading={testing === 'local'}
                    disabled={testing !== null || saving}
                    onClick={() => void test('local')}
                  >
                    测试本地连接
                  </Button>
                  <Button
                    icon={<SaveOutlined />}
                    loading={saving || testing === 'local'}
                    disabled={testing !== null || saving}
                    onClick={() => void saveAndTest('local')}
                  >
                    保存并测试连接
                  </Button>
                  <Button type="link" style={{ paddingInline: 4 }} onClick={() => void openExternal(OLLAMA_DOWNLOAD_URL)}>
                    下载 Ollama
                  </Button>
                </Space>
                {testResults.local ? <TestResult result={testResults.local} /> : null}
              </div>
            </div>

            <div className="ag-panel" style={{ flex: 1 }}>
              <div className="ag-panel-head">
                <h2 className="ag-panel-title">云端大模型服务</h2>
                <Tag bordered={false} color={hasCloudKey ? 'blue' : undefined}>
                  {hasCloudKey ? '已保存 API Key' : '未配置 Key'}
                </Tag>
              </div>
              <div className="ag-panel-body">
                <div className="ag-kv" style={{ marginBottom: 10 }}>
                  <span className="k">API Key</span>
                  <span className="v">
                    {settings?.has_cloud_api_key
                      ? form.clearCloudKey
                        ? '保存后将清除已保存的 Key'
                        : '已加密保存在本机，页面不回显'
                      : '尚未保存'}
                  </span>
                </div>
                <div className="ag-field-block" style={{ marginBottom: 10 }}>
                  <label>常用服务快速填充</label>
                  <Space size={6} wrap>
                    {CLOUD_PRESETS.map((preset) => (
                      <Button
                        key={preset.key}
                        size="small"
                        type={
                          form.cloudBaseUrl.trim() === preset.baseUrl &&
                          form.cloudModel.trim() === preset.model
                            ? 'primary'
                            : 'default'
                        }
                        onClick={() => applyCloudPreset(preset)}
                      >
                        {preset.label}
                      </Button>
                    ))}
                  </Space>
                  <div className="ag-hint" style={{ marginTop: 6 }}>
                    点击后会自动填入对应的接口地址和模型名称，你只需填写自己的 API Key。
                  </div>
                </div>
                <div className="ag-field-block" style={{ marginBottom: 10 }}>
                  <label htmlFor="llm-cloud-url">接口地址</label>
                  <Input
                    id="llm-cloud-url"
                    value={form.cloudBaseUrl}
                    onChange={(event) => update('cloudBaseUrl', event.target.value)}
                    placeholder="https://dashscope.aliyuncs.com/compatible-mode/v1"
                  />
                </div>
                <div className="ag-field-block" style={{ marginBottom: 10 }}>
                  <label htmlFor="llm-cloud-model">模型名称</label>
                  <Input
                    id="llm-cloud-model"
                    value={form.cloudModel}
                    onChange={(event) => update('cloudModel', event.target.value)}
                    placeholder="qwen-plus"
                  />
                </div>
                <div className="ag-field-block">
                  <label htmlFor="llm-cloud-key">API Key（留空表示不修改）</label>
                  <Input.Password
                    id="llm-cloud-key"
                    value={form.cloudApiKey}
                    onChange={(event) => update('cloudApiKey', event.target.value)}
                    placeholder={
                      settings?.has_cloud_api_key
                        ? '已保存，留空保持不变'
                        : '请输入云端服务的 API Key'
                    }
                    autoComplete="off"
                  />
                </div>
                {settings?.has_cloud_api_key ? (
                  <Checkbox
                    checked={form.clearCloudKey}
                    onChange={(event) => update('clearCloudKey', event.target.checked)}
                    style={{ marginTop: 8 }}
                  >
                    清除已保存的 API Key
                  </Checkbox>
                ) : null}
                <div className="ag-hint" style={{ marginTop: 10 }}>
                  千问 AI 平台新用户通常有免费额度（需实名，具体以平台当前规则为准）；也可以换成其他兼容的大模型服务。只有去除隐私信息后的页面和资料内容会发送给模型。
                </div>
                <Space wrap style={{ marginTop: 12 }}>
                  <Button
                    icon={<ApiOutlined />}
                    loading={testing === 'cloud'}
                    disabled={testing !== null || saving}
                    onClick={() => void test('cloud')}
                  >
                    测试云端连接
                  </Button>
                  <Button
                    icon={<SaveOutlined />}
                    loading={saving || testing === 'cloud'}
                    disabled={testing !== null || saving}
                    onClick={() => void saveAndTest('cloud')}
                  >
                    保存并测试连接
                  </Button>
                  <Button
                    type="link"
                    style={{ paddingInline: 4 }}
                    onClick={() => void openExternal(activePreset.consoleUrl)}
                  >
                    去{activePreset.shortLabel}控制台获取 API Key
                  </Button>
                </Space>
                <div className="ag-hint" style={{ marginTop: 6 }}>
                  真实模型能否调用取决于你的 API Key 和账户额度；我们无法在未填写 Key 的情况下替你验证。测试连接会发送一条极小的测试请求，不会包含你的个人资料。
                </div>
                {testResults.cloud ? <TestResult result={testResults.cloud} /> : null}
              </div>
            </div>
          </div>

          <div className="ag-hint" style={{ marginTop: 14 }}>
            安全说明：API Key 使用本机加密存储，不写入任务记录、日志或页面；模型只能在允许范围内协助填表，不能直接提交申请或读取私密信息。
          </div>

          <div className="ag-panel" style={{ marginTop: 14 }}>
            <div className="ag-panel-head">
              <h2 className="ag-panel-title">已授权网站</h2>
              <span className="ag-panel-meta">{sites.length} 个网站</span>
            </div>
            <div className="ag-panel-body">
              <div className="ag-hint" style={{ marginBottom: 10 }}>
                创建任务时粘贴任意 https 链接并勾选授权确认后，该网站会记录在这里。撤销后再次访问需要重新确认授权；已开始的任务请先在任务列表取消。
              </div>
              {sitesError ? (
                <Alert
                  type="error"
                  showIcon
                  message="无法读取已授权网站"
                  description={sitesError}
                  action={<Button size="small" onClick={() => void loadSites()}>重试</Button>}
                />
              ) : sitesLoading ? (
                <Skeleton active paragraph={{ rows: 2 }} />
              ) : sites.length === 0 ? (
                <div className="ag-muted">尚未授权任何网站。创建任务时粘贴 https 链接并确认授权即可。</div>
              ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {sites.map((site) => (
                    <div
                      key={site.origin}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 12,
                        padding: '10px 12px',
                        borderRadius: 8,
                        border: '1px solid rgba(128, 128, 128, 0.22)',
                      }}
                    >
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontWeight: 600, wordBreak: 'break-all' }}>{site.host}</div>
                        <div className="ag-hint">
                          {site.origin} · 授权于 {formatDateTime(site.authorized_at)} · 最近使用{' '}
                          {formatDateTime(site.last_used_at)}
                        </div>
                      </div>
                      <Popconfirm
                        title="撤销该网站授权？"
                        description="撤销后再次访问该网站需要重新确认授权。"
                        okText="撤销"
                        cancelText="取消"
                        onConfirm={() => void revokeSite(site.origin)}
                      >
                        <Button
                          danger
                          size="small"
                          loading={revokingOrigin === site.origin}
                          disabled={revokingOrigin !== null}
                        >
                          撤销授权
                        </Button>
                      </Popconfirm>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </>
  );
}
