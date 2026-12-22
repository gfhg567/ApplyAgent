import { useEffect, useRef, useState } from 'react';
import { Alert, App, Button, Checkbox, Form, Input, Modal, Select, Space, Tag } from 'antd';
import { useQueryClient } from '@tanstack/react-query';
import type { CreateTaskInput, FormType, LLMSettings } from '../../shared/protocol';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { resolveIdempotencyKey, type IdempotencyAttempt } from '../api/idempotency';
import {
  queryKeys,
  useAuthorizedSites,
  useEnvironment,
  useLlmSettings,
  useResumes,
} from '../api/hooks';
import { formatDateTime } from '../utils/format';

interface CreateTaskFormValues {
  apply_url: string;
  company_name: string;
  title: string;
  form_type: FormType;
  resume_version_id?: string;
}

interface DuplicateState {
  message: string;
  existingTaskId: string | null;
}

const DEMO_FORMS: Array<{ label: string; path: string; formType: FormType; title: string }> = [
  { label: '标准表单', path: '/forms/standard', formType: 'standard', title: '后端开发工程师（校招）' },
  { label: '动态联动表单', path: '/forms/dynamic', formType: 'dynamic', title: '前端开发工程师（校招）' },
  { label: '多步草稿表单', path: '/forms/multistep', formType: 'multistep', title: '算法工程师（校招）' },
];

function safeParseUrl(value: string | undefined): URL | null {
  if (!value || !value.trim()) return null;
  try {
    return new URL(value.trim());
  } catch {
    return null;
  }
}

function isLoopbackHostname(hostname: string): boolean {
  const host = hostname.toLowerCase().replace(/^\[|\]$/g, '');
  return host === 'localhost' || host === '127.0.0.1' || host === '::1' || host.endsWith('.local');
}

function canonicalOriginOf(url: URL): string {
  const port = url.port ? Number(url.port) : url.protocol === 'https:' ? 443 : 80;
  return `${url.protocol}//${url.hostname.toLowerCase()}:${port}`;
}

function describeAiStatus(settings: LLMSettings | undefined): string {
  if (!settings || settings.mode === 'off') {
    return 'AI 未启用：仅按固定规则填写已识别字段，其余字段会请你补充（可到「模型设置」启用云端 API）。';
  }
  if (settings.mode === 'cloud') {
    return settings.cloud_ready
      ? `AI 已启用（云端 API · ${settings.cloud_model}）：自动识别字段、匹配下拉选项并为开放题草拟答案，草稿需你核对确认。`
      : '已选择云端 API 但尚未配置 API Key，请到「模型设置」完成配置。';
  }
  if (settings.mode === 'local') {
    return settings.local_ready
      ? `AI 已启用（本地模型 · ${settings.local_model}）：自动识别字段、匹配下拉选项并为开放题草拟答案。`
      : '本地模型尚未配置完成，请到「模型设置」检查。';
  }
  return settings.local_ready || settings.cloud_ready
    ? 'AI 已启用（本地优先 + 云端兜底）：自动识别字段、匹配下拉选项并为开放题草拟答案，草稿需你核对确认。'
    : '混合模式尚未配置可用模型，请到「模型设置」检查。';
}

export interface CreateTaskPrefill {
  apply_url: string;
  company_name?: string;
  title?: string;
}

export function CreateTaskModal({
  open,
  onClose,
  onCreated,
  initialValues,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (taskId: string) => void;
  initialValues?: CreateTaskPrefill;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<CreateTaskFormValues>();
  const queryClient = useQueryClient();
  const envQuery = useEnvironment();
  const resumesQuery = useResumes();
  const [submitting, setSubmitting] = useState(false);
  const [duplicate, setDuplicate] = useState<DuplicateState | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [riskConfirmed, setRiskConfirmed] = useState(false);
  const inFlightRef = useRef(false);
  const attemptRef = useRef<IdempotencyAttempt | null>(null);
  const lastValuesRef = useRef<CreateTaskFormValues | null>(null);

  const env = envQuery.data;
  const demoBase = env?.mode === 'local-mock' ? env.mockAtsBaseUrl : null;
  const realSiteMode = Boolean(env?.realSitePilot && !demoBase);
  const applyUrlValue = Form.useWatch('apply_url', form);
  const llmQuery = useLlmSettings(Boolean(open && realSiteMode));
  const sitesQuery = useAuthorizedSites(Boolean(open && realSiteMode));
  const parsedApplyUrl = safeParseUrl(applyUrlValue);
  const httpApplyUrl =
    parsedApplyUrl &&
    (parsedApplyUrl.protocol === 'https:' || parsedApplyUrl.protocol === 'http:')
      ? parsedApplyUrl
      : null;
  const derivedOrigin = httpApplyUrl ? canonicalOriginOf(httpApplyUrl) : null;
  const isRemoteLink = Boolean(
    httpApplyUrl && !isLoopbackHostname(httpApplyUrl.hostname),
  );
  const alreadyAuthorized = Boolean(
    derivedOrigin &&
      (sitesQuery.data?.items ?? []).some((site) => site.origin === derivedOrigin),
  );
  const aiStatusText = describeAiStatus(llmQuery.data);

  useEffect(() => {
    if (!open) return;
    setDuplicate(null);
    setErrorText(null);
    setRiskConfirmed(false);
    attemptRef.current = null;
    lastValuesRef.current = null;
    if (initialValues) {
      form.setFieldsValue({
        apply_url: initialValues.apply_url,
        company_name: initialValues.company_name || '未知企业',
        title: initialValues.title || '校招岗位',
        form_type: 'standard',
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialValues?.apply_url]);

  const applyDemoForm = (item: (typeof DEMO_FORMS)[number]) => {
    if (!demoBase) return;
    form.setFieldsValue({
      apply_url: `${demoBase}${item.path}`,
      company_name: '本地模拟企业',
      title: item.title,
      form_type: item.formType,
    });
    setDuplicate(null);
    setErrorText(null);
  };

  const submitValues = async (values: CreateTaskFormValues, confirmDuplicate: boolean) => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setSubmitting(true);
    setErrorText(null);
    lastValuesRef.current = values;

    const input: CreateTaskInput = {
      apply_url: values.apply_url.trim(),
      company_name: values.company_name.trim() || '未知企业',
      title: values.title.trim() || '校招岗位',
      form_type: values.form_type ?? 'standard',
      resume_version_id: values.resume_version_id || null,
      confirm_duplicate: confirmDuplicate,
      ...(realSiteMode ? { site_authorized: riskConfirmed } : {}),
    };

    try {
      const attempt = resolveIdempotencyKey(attemptRef.current, JSON.stringify(input));
      attemptRef.current = attempt.next;
      const res = await getBridge().createTask(input, attempt.key);
      if (res.ok) {
        attemptRef.current = null;
        lastValuesRef.current = null;
        setDuplicate(null);
        setRiskConfirmed(false);
        form.resetFields();
        void queryClient.invalidateQueries({ queryKey: ['tasks'] });
        void queryClient.invalidateQueries({ queryKey: queryKeys.jobs });
        void queryClient.invalidateQueries({ queryKey: queryKeys.authorizedSites });
        message.success('投递任务已创建');
        onClose();
        onCreated(res.data.task_id);
        return;
      }
      if (res.error.code === 'DUPLICATE_APPLICATION') {
        const details = res.error.details ?? {};
        const existingTaskId =
          typeof details.existing_task_id === 'string' ? details.existing_task_id : null;
        setDuplicate({ message: res.error.message, existingTaskId });
        return;
      }
      setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      inFlightRef.current = false;
      setSubmitting(false);
    }
  };

  const handleClose = () => {
    if (inFlightRef.current) return;
    setDuplicate(null);
    setErrorText(null);
    setRiskConfirmed(false);
    form.resetFields();
    attemptRef.current = null;
    lastValuesRef.current = null;
    onClose();
  };

  const confirmDuplicateCreate = () => {
    const values = lastValuesRef.current;
    if (!values) return;
    void submitValues(values, true);
  };

  const goExistingTask = () => {
    const id = duplicate?.existingTaskId;
    if (!id) return;
    handleClose();
    onCreated(id);
  };

  const resumeOptions = (resumesQuery.data?.items ?? []).map((item) => ({
    value: item.resume_id,
    label: `${item.display_name} · ${
      item.pending_count > 0 ? `${item.pending_count} 项待确认` : '已确认'
    } · ${formatDateTime(item.created_at).slice(0, 16)}`,
  }));

  return (
    <Modal
      open={open}
      title="新建投递任务"
      width={580}
      onCancel={handleClose}
      maskClosable={!submitting}
      closable={!submitting}
      keyboard={!submitting}
      destroyOnHidden
      footer={[
        <Button key="cancel" onClick={handleClose} disabled={submitting}>
          取消
        </Button>,
        <Button
          key="submit"
          type="primary"
          htmlType="submit"
          form="ag-create-task-form"
          loading={submitting}
          disabled={
            Boolean(duplicate) || (realSiteMode && isRemoteLink && !riskConfirmed)
          }
        >
          创建任务
        </Button>,
      ]}
    >
      {realSiteMode ? (
        <Alert
          style={{ marginBottom: 16 }}
          type="warning"
          showIcon
          message="访问真实招聘网站（支持任意 HTTPS 链接）"
          description={
            <div>
              <div>
                请确认你已获得访问该网站并代你填写申请的授权，仅使用本人账号投递；登录与验证码由你本人在可见浏览器中完成；到达提交、报名或发送消息前会暂停，必须由你确认后才会继续。
              </div>
              <Space size={6} wrap style={{ marginTop: 8 }}>
                {derivedOrigin ? (
                  <Tag bordered={false} color={alreadyAuthorized ? 'green' : 'orange'}>
                    {alreadyAuthorized ? '已授权过' : '首次访问'} · {derivedOrigin}
                  </Tag>
                ) : (
                  <span className="ag-hint">粘贴链接后显示目标网站</span>
                )}
              </Space>
              <div className="ag-hint" style={{ marginTop: 8 }}>
                {aiStatusText}
              </div>
            </div>
          }
        />
      ) : null}

      {demoBase ? (
        <div className="ag-demo-box">
          <div className="ag-demo-box-title">本地演示模式</div>
          <div className="ag-demo-box-desc">
            本地模拟招聘站点已启动：{demoBase}。以下链接仅用于本地模拟流程，不访问真实招聘网站。
          </div>
          <Space size={6} wrap>
            {DEMO_FORMS.map((item) => (
              <Button key={item.path} size="small" onClick={() => applyDemoForm(item)}>
                {item.label}
              </Button>
            ))}
          </Space>
        </div>
      ) : null}

      <Form<CreateTaskFormValues>
        id="ag-create-task-form"
        form={form}
        layout="vertical"
        requiredMark={false}
        initialValues={{ form_type: 'standard' }}
        onFinish={(values) => void submitValues(values, false)}
        onValuesChange={(changed) => {
          if (changed.apply_url !== undefined) setRiskConfirmed(false);
          setErrorText(null);
          if (duplicate) setDuplicate(null);
        }}
      >
        {realSiteMode ? (
          <Form.Item>
            <Checkbox
              checked={riskConfirmed}
              onChange={(e) => setRiskConfirmed(e.target.checked)}
            >
              我确认已获得访问该网站并代我填写申请的授权，仅使用本人账号；不绕过验证码或风控，登录由本人完成，提交前由我确认
            </Checkbox>
          </Form.Item>
        ) : null}

        <Form.Item
          name="apply_url"
          label="岗位申请链接"
          rules={[
            { required: true, message: '请输入岗位申请链接' },
            {
              validator: (_rule, value: string | undefined) => {
                if (!value) return Promise.resolve();
                let url: URL;
                try {
                  url = new URL(value.trim());
                } catch {
                  return Promise.reject(new Error('请输入 http:// 或 https:// 开头的完整链接'));
                }
                if (url.protocol !== 'http:' && url.protocol !== 'https:') {
                  return Promise.reject(new Error('请输入 http:// 或 https:// 开头的完整链接'));
                }
                if (realSiteMode && url.protocol !== 'https:') {
                  return Promise.reject(new Error('真实站点模式仅支持 https:// 开头的链接'));
                }
                return Promise.resolve();
              },
            },
          ]}
        >
          <Input placeholder="https://careers.example.com/apply/..." maxLength={2048} autoFocus />
        </Form.Item>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <Form.Item
            name="company_name"
            label="企业名称"
            rules={[{ required: true, message: '请输入企业名称' }]}
          >
            <Input placeholder="例如：示例科技" maxLength={200} />
          </Form.Item>
          <Form.Item
            name="title"
            label="岗位名称"
            rules={[{ required: true, message: '请输入岗位名称' }]}
          >
            <Input placeholder="例如：后端开发工程师" maxLength={200} />
          </Form.Item>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <Form.Item name="form_type" label="表单形态" rules={[{ required: true }]}>
            <Select
              options={[
                { value: 'standard', label: '标准表单' },
                { value: 'dynamic', label: '动态联动表单' },
                { value: 'multistep', label: '多步草稿表单' },
              ]}
            />
          </Form.Item>
          <Form.Item name="resume_version_id" label="简历版本（可选）">
            <Select
              allowClear
              loading={resumesQuery.isLoading}
              placeholder="默认使用个人资料中已保存的信息"
              options={resumeOptions}
              notFoundContent="尚未上传简历"
            />
          </Form.Item>
        </div>

        {duplicate ? (
          <Alert
            type="warning"
            showIcon
            message="检测到可能重复投递"
            description={
              <div>
                <div style={{ marginBottom: 8 }}>{duplicate.message}</div>
                <Space>
                  {duplicate.existingTaskId ? (
                    <Button size="small" onClick={goExistingTask}>
                      查看已有任务
                    </Button>
                  ) : null}
                  <Button size="small" type="primary" loading={submitting} onClick={confirmDuplicateCreate}>
                    仍然创建新任务
                  </Button>
                </Space>
              </div>
            }
          />
        ) : null}

        {errorText ? (
          <Alert
            className="ag-form-error"
            type="error"
            showIcon
            message="创建任务失败"
            description={errorText}
          />
        ) : null}
      </Form>
    </Modal>
  );
}
