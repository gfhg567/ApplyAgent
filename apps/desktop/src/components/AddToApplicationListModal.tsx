import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, App, Button, Checkbox, Form, Input, Modal, Select, Space, Tag } from 'antd';
import { useQueryClient } from '@tanstack/react-query';
import type {
  ApiResult,
  ApplicationListCreateItemInput,
  ApplicationListDetail,
  DiscoveryJobCard,
} from '../../shared/protocol';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import {
  invalidateApplicationListQueries,
  queryKeys,
  useApplicationLists,
  useAuthorizedSites,
} from '../api/hooks';
import {
  APPLICATION_LIST_STATUS_META,
  collectRemoteHttpsOrigins,
  findUnauthorizedOrigins,
} from '../utils/applicationLists';

const NEW_LIST_VALUE = '__new__';

interface AddToApplicationListFormValues {
  target_list_id: string;
  name?: string;
}

export function AddToApplicationListModal({
  open,
  jobs,
  onClose,
  onAdded,
}: {
  open: boolean;
  jobs: DiscoveryJobCard[];
  onClose: () => void;
  onAdded?: (listId: string) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<AddToApplicationListFormValues>();
  const queryClient = useQueryClient();
  const listsQuery = useApplicationLists();
  const sitesQuery = useAuthorizedSites(open);
  const [submitting, setSubmitting] = useState(false);
  const [riskConfirmed, setRiskConfirmed] = useState(false);
  const [autoStart, setAutoStart] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const inFlightRef = useRef(false);
  const targetListId = Form.useWatch('target_list_id', form) ?? NEW_LIST_VALUE;

  const selectableLists = useMemo(
    () => (listsQuery.data?.items ?? []).filter((item) => item.status !== 'completed'),
    [listsQuery.data],
  );
  const authorizedOrigins = useMemo(
    () => (sitesQuery.data?.items ?? []).map((site) => site.origin),
    [sitesQuery.data],
  );
  const remoteOrigins = useMemo(
    () => collectRemoteHttpsOrigins(jobs.map((job) => job.apply_url)),
    [jobs],
  );
  const unauthorizedOrigins = useMemo(
    () => findUnauthorizedOrigins(remoteOrigins, authorizedOrigins),
    [remoteOrigins, authorizedOrigins],
  );
  const requiresAuthorization = remoteOrigins.length > 0 && unauthorizedOrigins.length > 0;
  const submitBlocked = Boolean(requiresAuthorization && !riskConfirmed);
  const isNewList = targetListId === NEW_LIST_VALUE;

  useEffect(() => {
    if (!open) return;
    form.setFieldsValue({ target_list_id: NEW_LIST_VALUE, name: '' });
    setRiskConfirmed(false);
    setAutoStart(false);
    setErrorText(null);
    void listsQuery.refetch();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const handleClose = () => {
    if (inFlightRef.current) return;
    onClose();
  };

  const submit = async () => {
    if (inFlightRef.current || jobs.length === 0) return;
    inFlightRef.current = true;
    setSubmitting(true);
    setErrorText(null);
    try {
      const items: ApplicationListCreateItemInput[] = jobs.map((job) => ({
        apply_url: job.apply_url,
        company_name: job.company_name || null,
        title: job.title || null,
        resume_version_id: null,
        batch_name: job.batch_name ?? null,
        external_id: job.external_id ?? null,
        confirm_duplicate: false,
      }));
      const siteAuthorized =
        riskConfirmed || (remoteOrigins.length > 0 && unauthorizedOrigins.length === 0);
      const bridge = getBridge();
      let res: ApiResult<ApplicationListDetail>;
      if (isNewList) {
        const name = (form.getFieldValue('name') as string | undefined)?.trim() || null;
        res = await bridge.createApplicationList({
          name,
          site_authorized: siteAuthorized,
          auto_start: autoStart,
          items,
        });
      } else {
        const detailRes = await bridge.getApplicationList(targetListId);
        if (!detailRes.ok) {
          setErrorText(describeApiError(new ApiClientError(detailRes.status, detailRes.error)));
          return;
        }
        res = await bridge.appendApplicationListItems(targetListId, {
          expected_revision: detailRes.data.revision,
          site_authorized: siteAuthorized,
          auto_start: autoStart,
          items,
        });
      }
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
          `已加入清单，但有 ${invalidCount} 条未能创建投递任务（可能是重复投递或链接无效），可在投递清单查看原因`,
        );
      } else {
        message.success(
          detail.status === 'running'
            ? `已加入「${detail.name}」并开始投递`
            : `已加入投递清单「${detail.name}」`,
        );
      }
      onAdded?.(detail.list_id);
      form.resetFields();
      onClose();
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      inFlightRef.current = false;
      setSubmitting(false);
    }
  };

  return (
    <Modal
      open={open}
      title={`加入投递清单（${jobs.length} 个岗位）`}
      width={640}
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
          loading={submitting}
          disabled={submitBlocked || jobs.length === 0}
          onClick={() => void submit()}
        >
          加入投递清单
        </Button>,
      ]}
    >
      <div
        style={{
          maxHeight: 180,
          overflowY: 'auto',
          border: '1px solid rgba(128, 128, 128, 0.22)',
          borderRadius: 8,
          padding: '6px 12px',
          marginBottom: 14,
        }}
      >
        {jobs.map((job) => (
          <div key={job.id} style={{ padding: '6px 0', minWidth: 0 }}>
            <div style={{ fontWeight: 600, fontSize: 13 }}>{job.title}</div>
            <div className="ag-hint" style={{ marginTop: 2, wordBreak: 'break-all' }}>
              {job.company_name} · {job.apply_url}
            </div>
          </div>
        ))}
      </div>

      {remoteOrigins.length > 0 ? (
        <Alert
          style={{ marginBottom: 14 }}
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
            </div>
          }
        />
      ) : null}

      <Form<AddToApplicationListFormValues>
        form={form}
        layout="vertical"
        requiredMark={false}
        initialValues={{ target_list_id: NEW_LIST_VALUE }}
        onValuesChange={() => setErrorText(null)}
      >
        <Form.Item name="target_list_id" label="加入哪个投递清单">
          <Select
            options={[
              { value: NEW_LIST_VALUE, label: '＋ 新建投递清单' },
              ...selectableLists.map((item) => ({
                value: item.list_id,
                label: `${item.name} · ${APPLICATION_LIST_STATUS_META[item.status]?.label ?? item.status} · ${item.total_count} 条`,
              })),
            ]}
          />
        </Form.Item>
        {isNewList ? (
          <Form.Item name="name" label="新清单名称（可选）">
            <Input placeholder="例如：2027 春招第一批（不填则默认「投递清单」）" maxLength={100} />
          </Form.Item>
        ) : null}
      </Form>

      {remoteOrigins.length > 0 ? (
        <div style={{ marginBottom: 10 }}>
          <Checkbox
            checked={riskConfirmed}
            onChange={(event) => setRiskConfirmed(event.target.checked)}
          >
            我确认授权访问这些网站，仅使用本人账号投递；不绕过验证码或风控，登录由本人完成，提交前由我确认
          </Checkbox>
          {requiresAuthorization && !riskConfirmed ? (
            <div className="ag-hint" style={{ marginTop: 4 }}>
              有首次访问的网站，需要先勾选确认后才能加入。
            </div>
          ) : null}
        </div>
      ) : null}

      <div style={{ marginBottom: 6 }}>
        <Checkbox checked={autoStart} onChange={(event) => setAutoStart(event.target.checked)}>
          {isNewList ? '创建后立即开始投递' : '加入后立即开始投递'}
        </Checkbox>
        <div className="ag-hint" style={{ marginTop: 4 }}>
          不勾选时会先保存到清单，之后可在「投递清单」里点击「开始投递」；已在进行中的清单会自动接着推进。
        </div>
      </div>

      {errorText ? (
        <Alert
          className="ag-form-error"
          style={{ marginTop: 12 }}
          type="error"
          showIcon
          message="加入投递清单失败"
          description={errorText}
        />
      ) : null}
    </Modal>
  );
}
