import { useMemo, useRef, useState } from 'react';
import { Alert, App, Button, Checkbox, Form, Input, Modal, Select, Space, Tag } from 'antd';
import { useQueryClient } from '@tanstack/react-query';
import type { CreateApplicationListInput } from '../../shared/protocol';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import {
  invalidateApplicationListQueries,
  queryKeys,
  useAuthorizedSites,
  useEnvironment,
  useResumes,
} from '../api/hooks';
import {
  collectRemoteHttpsOrigins,
  findUnauthorizedOrigins,
  parseApplyUrlLines,
} from '../utils/applicationLists';
import { formatDateTime } from '../utils/format';

interface CreateApplicationListFormValues {
  name?: string;
  apply_urls: string;
  resume_version_id?: string;
}

export function CreateApplicationListModal({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (listId: string) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<CreateApplicationListFormValues>();
  const queryClient = useQueryClient();
  const envQuery = useEnvironment();
  const resumesQuery = useResumes();
  const sitesQuery = useAuthorizedSites(open);
  const [submitting, setSubmitting] = useState(false);
  const [riskConfirmed, setRiskConfirmed] = useState(false);
  const [autoStart, setAutoStart] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const inFlightRef = useRef(false);

  const env = envQuery.data;
  const demoBase = env?.mode === 'local-mock' ? env.mockAtsBaseUrl : null;
  const realSiteMode = Boolean(env?.realSitePilot && !demoBase);
  const urlsValue = Form.useWatch('apply_urls', form) ?? '';
  const parsed = useMemo(
    () => parseApplyUrlLines(urlsValue, { requireHttps: realSiteMode }),
    [urlsValue, realSiteMode],
  );
  const authorizedOrigins = useMemo(
    () => (sitesQuery.data?.items ?? []).map((site) => site.origin),
    [sitesQuery.data],
  );
  const remoteOrigins = useMemo(
    () => collectRemoteHttpsOrigins(parsed.urls),
    [parsed.urls],
  );
  const unauthorizedOrigins = useMemo(
    () => findUnauthorizedOrigins(remoteOrigins, authorizedOrigins),
    [remoteOrigins, authorizedOrigins],
  );
  const requiresAuthorization = remoteOrigins.length > 0 && unauthorizedOrigins.length > 0;
  const submitBlocked = Boolean(requiresAuthorization && !riskConfirmed);

  const resetState = () => {
    form.resetFields();
    setRiskConfirmed(false);
    setAutoStart(false);
    setErrorText(null);
  };

  const handleClose = () => {
    if (inFlightRef.current) return;
    resetState();
    onClose();
  };

  const submitValues = async (values: CreateApplicationListFormValues) => {
    if (inFlightRef.current) return;
    const parsedNow = parseApplyUrlLines(values.apply_urls ?? '', {
      requireHttps: realSiteMode,
    });
    if (parsedNow.urls.length === 0) {
      setErrorText('请至少输入一个有效的岗位申请链接');
      return;
    }
    inFlightRef.current = true;
    setSubmitting(true);
    setErrorText(null);

    const input: CreateApplicationListInput = {
      name: values.name?.trim() || null,
      site_authorized:
        riskConfirmed || (remoteOrigins.length > 0 && unauthorizedOrigins.length === 0),
      auto_start: autoStart,
      items: parsedNow.urls.map((applyUrl) => ({
        apply_url: applyUrl,
        company_name: null,
        title: null,
        resume_version_id: values.resume_version_id || null,
        batch_name: null,
        external_id: null,
        confirm_duplicate: false,
      })),
    };

    try {
      const res = await getBridge().createApplicationList(input);
      if (!res.ok) {
        setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      const detail = res.data;
      const invalidCount = detail.items.filter((item) => item.state === 'invalid').length;
      queryClient.setQueryData(queryKeys.applicationList(detail.list_id), detail);
      invalidateApplicationListQueries(queryClient);
      void queryClient.invalidateQueries({ queryKey: ['tasks'] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.authorizedSites });
      if (invalidCount > 0) {
        message.warning(
          `清单已创建，但有 ${invalidCount} 条链接无法创建投递任务，已在清单中列出原因`,
        );
      } else {
        message.success(
          detail.status === 'running' ? '投递清单已创建并开始投递' : '投递清单已创建',
        );
      }
      resetState();
      onCreated(detail.list_id);
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      inFlightRef.current = false;
      setSubmitting(false);
    }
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
      title="新建投递清单"
      width={600}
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
          form="ag-create-list-form"
          loading={submitting}
          disabled={submitBlocked}
        >
          创建清单
        </Button>,
      ]}
    >
      {remoteOrigins.length > 0 ? (
        <Alert
          style={{ marginBottom: 16 }}
          type="warning"
          showIcon
          message="访问真实招聘网站（支持任意 HTTPS 链接）"
          description={
            <div>
              <div>
                请确认你已获得访问这些网站并代你填写申请的授权，仅使用本人账号投递；登录与验证码由你本人在可见浏览器中完成；到达提交、报名或发送消息前会暂停，必须由你确认后才会继续。
              </div>
              <Space size={6} wrap style={{ marginTop: 8 }}>
                {remoteOrigins.map((origin) => {
                  const authorized = !unauthorizedOrigins.includes(origin);
                  return (
                    <Tag key={origin} bordered={false} color={authorized ? 'green' : 'orange'}>
                      {authorized ? '已授权过' : '首次访问'} · {origin}
                    </Tag>
                  );
                })}
              </Space>
              <div className="ag-hint" style={{ marginTop: 8 }}>
                链接会按粘贴顺序逐条推进；某条需要你补充信息、登录或确认时，清单会自动停下来等你处理。
              </div>
            </div>
          }
        />
      ) : null}

      <Form<CreateApplicationListFormValues>
        id="ag-create-list-form"
        form={form}
        layout="vertical"
        requiredMark={false}
        onFinish={(values) => void submitValues(values)}
        onValuesChange={(changed) => {
          if (changed.apply_urls !== undefined) setRiskConfirmed(false);
          setErrorText(null);
        }}
      >
        <Form.Item name="name" label="清单名称（可选）">
          <Input placeholder="例如：2027 春招第一批（不填则默认「投递清单」）" maxLength={100} />
        </Form.Item>

        <Form.Item
          name="apply_urls"
          label="岗位申请链接"
          rules={[
            {
              validator: (_rule, value: string | undefined) => {
                const result = parseApplyUrlLines(value ?? '', { requireHttps: realSiteMode });
                if (result.urls.length === 0) {
                  return Promise.reject(new Error('请至少输入一个有效的岗位申请链接'));
                }
                return Promise.resolve();
              },
            },
          ]}
        >
          <Input.TextArea
            placeholder={'每行粘贴一个岗位申请链接，例如：\nhttps://careers.example.com/apply/1001\nhttps://careers.example.com/apply/1002'}
            autoSize={{ minRows: 6, maxRows: 12 }}
            spellCheck={false}
          />
        </Form.Item>

        <div className="ag-hint" style={{ marginTop: -14, marginBottom: 12 }}>
          一行一个链接，系统会自动去掉首尾空格和空行，重复链接只保留一条。
          {parsed.urls.length > 0 ? ` 已识别 ${parsed.urls.length} 条有效链接。` : ''}
          {parsed.duplicateCount > 0 ? ` 已自动去掉 ${parsed.duplicateCount} 条重复链接。` : ''}
        </div>

        {parsed.invalid.length > 0 ? (
          <Alert
            style={{ marginBottom: 16 }}
            type="warning"
            showIcon
            message={`有 ${parsed.invalid.length} 行无法识别，不会加入本次清单`}
            description={
              <div>
                {parsed.invalid.slice(0, 6).map((entry, index) => (
                  <div key={`${entry.value}-${index}`}>
                    <span className="ag-mono">{entry.value}</span>：{entry.reason}
                  </div>
                ))}
                {parsed.invalid.length > 6 ? (
                  <div className="ag-hint">… 还有 {parsed.invalid.length - 6} 行，请检查粘贴内容</div>
                ) : null}
              </div>
            }
          />
        ) : null}

        <Form.Item name="resume_version_id" label="简历版本（可选）">
          <Select
            allowClear
            loading={resumesQuery.isLoading}
            placeholder="默认使用个人资料中已保存的信息"
            options={resumeOptions}
            notFoundContent="尚未上传简历"
          />
        </Form.Item>

        {remoteOrigins.length > 0 ? (
          <Form.Item style={{ marginBottom: 10 }}>
            <Checkbox
              checked={riskConfirmed}
              onChange={(event) => setRiskConfirmed(event.target.checked)}
            >
              我确认授权访问这些网站，仅使用本人账号投递；不绕过验证码或风控，登录由本人完成，提交前由我确认
            </Checkbox>
            {requiresAuthorization && !riskConfirmed ? (
              <div className="ag-hint" style={{ marginTop: 4 }}>
                有首次访问的网站，需要先勾选确认后才能创建。
              </div>
            ) : null}
          </Form.Item>
        ) : null}

        <Form.Item style={{ marginBottom: 6 }}>
          <Checkbox checked={autoStart} onChange={(event) => setAutoStart(event.target.checked)}>
            创建后立即开始投递
          </Checkbox>
          <div className="ag-hint" style={{ marginTop: 4 }}>
            不勾选时清单会先保存为草稿，之后可在清单详情里点击「开始投递」。
          </div>
        </Form.Item>

        {errorText ? (
          <Alert
            className="ag-form-error"
            type="error"
            showIcon
            message="创建清单失败"
            description={errorText}
          />
        ) : null}
      </Form>
    </Modal>
  );
}
