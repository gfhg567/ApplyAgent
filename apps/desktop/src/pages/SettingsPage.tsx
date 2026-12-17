import { useEffect, useState } from 'react';
import { Alert, App, Button, Checkbox, Input, Radio, Skeleton, Tag } from 'antd';
import { ApiOutlined, SaveOutlined } from '@ant-design/icons';
import type {
  LLMConnectionTestResult,
  LLMMode,
  LLMSettings,
  LLMSettingsUpdateInput,
  LLMTarget,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';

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
  { value: 'cloud', label: '云端 API', desc: '千问等 OpenAI 兼容服务，推理更强' },
  { value: 'hybrid', label: '本地优先 + 云端兜底', desc: '日常走本地；本地失败或不确定时再调云端' },
];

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

  const save = async () => {
    if (saving) return;
    setSaving(true);
    setSaveError(null);
    try {
      const res = await getBridge().updateLlmSettings(buildUpdateInput());
      if (!res.ok) {
        setSaveError(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      setSettings(res.data);
      setForm(toForm(res.data));
      message.success('模型设置已保存');
    } catch (exc) {
      setSaveError(describeApiError(exc));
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
    }
  };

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
                没有填写云端 API Key 时，混合模式会自动只用本地模型；如果本地模型不可用，任务会退回固定规则并提示你补充信息。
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
                <Button
                  icon={<ApiOutlined />}
                  loading={testing === 'local'}
                  disabled={testing !== null}
                  onClick={() => void test('local')}
                  style={{ marginTop: 12 }}
                >
                  测试本地连接
                </Button>
                {testResults.local ? <TestResult result={testResults.local} /> : null}
              </div>
            </div>

            <div className="ag-panel" style={{ flex: 1 }}>
              <div className="ag-panel-head">
                <h2 className="ag-panel-title">云端 API（OpenAI 兼容）</h2>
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
                  千问 AI 平台新用户通常有免费额度（需实名，具体以平台当前规则为准）；也可以换成其他 OpenAI 兼容服务。只有脱敏后的页面和资料引用会发送给模型。
                </div>
                <Button
                  icon={<ApiOutlined />}
                  loading={testing === 'cloud'}
                  disabled={testing !== null}
                  onClick={() => void test('cloud')}
                  style={{ marginTop: 12 }}
                >
                  测试云端连接
                </Button>
                {testResults.cloud ? <TestResult result={testResults.cloud} /> : null}
              </div>
            </div>
          </div>

          <div className="ag-hint" style={{ marginTop: 14 }}>
            安全说明：API Key 使用本机加密存储，不写入任务记录、日志或页面；模型输出仍受严格动作白名单约束，不能直接提交申请或读取私密信息。
          </div>
        </>
      )}
    </>
  );
}
