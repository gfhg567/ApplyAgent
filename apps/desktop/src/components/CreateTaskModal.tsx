import { useRef, useState } from 'react';
import { Alert, App, Button, Checkbox, Form, Input, Modal, Select, Space } from 'antd';
import { useQueryClient } from '@tanstack/react-query';
import type { CreateTaskInput, FormType } from '../../shared/protocol';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { resolveIdempotencyKey, type IdempotencyAttempt } from '../api/idempotency';
import { queryKeys, useEnvironment, useResumes } from '../api/hooks';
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

const REAL_PILOT_TARGET = {
  apply_url: 'https://aihuanxin.cn/honghu/#/practiceApply?id=2130930977235935233',
  company_name: '中国移动',
  title: '“焕新·鸿鹄”2027 研学冬令营（寒假线上实习）',
  form_type: 'standard' as FormType,
};

export function CreateTaskModal({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (taskId: string) => void;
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

  const applyRealPilotTarget = () => {
    form.setFieldsValue(REAL_PILOT_TARGET);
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
          disabled={Boolean(duplicate) || (env?.realSitePilot === true && !riskConfirmed)}
        >
          创建任务
        </Button>,
      ]}
    >
      {env?.realSitePilot && !demoBase ? (
        <Alert
          style={{ marginBottom: 16 }}
          type="warning"
          showIcon
          message="真实站点试验模式"
          description={
            <div>
              <div>
                首轮仅开放中国移动“焕新·鸿鹄”冬令营与招商局集团招聘官网（aihuanxin.cn / cmhk.zhiye.com）。请仅使用本人账号；登录与验证码由你本人在可见浏览器中完成；到达提交、报名或发送消息前会暂停，由你确认。
              </div>
              <Button size="small" style={{ marginTop: 8 }} onClick={applyRealPilotTarget}>
                填入中国移动冬令营
              </Button>
            </div>
          }
        />
      ) : null}

      {demoBase ? (
        <div className="ag-demo-box">
          <div className="ag-demo-box-title">本地演示环境 · Mock ATS</div>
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
        onValuesChange={() => {
          setErrorText(null);
          if (duplicate) setDuplicate(null);
        }}
      >
        {env?.realSitePilot && !demoBase ? (
          <Form.Item>
            <Checkbox
              checked={riskConfirmed}
              onChange={(e) => setRiskConfirmed(e.target.checked)}
            >
              我已知悉：不绕过验证码或风控，登录由本人完成，提交前由我确认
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
                try {
                  const url = new URL(value);
                  if (url.protocol === 'http:' || url.protocol === 'https:') {
                    return Promise.resolve();
                  }
                } catch {
                  // fall through
                }
                return Promise.reject(new Error('请输入 http:// 或 https:// 开头的完整链接'));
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
              placeholder="默认使用实时档案与记忆"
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
