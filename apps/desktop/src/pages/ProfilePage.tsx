import { useMemo, useState } from 'react';
import { Alert, App, Button, Empty, Input, Modal, Select, Skeleton, Table, Tag } from 'antd';
import type { TableProps } from 'antd';
import { EditOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type { ProfileField, SensitivityLevel } from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { invalidateResumeQueries, useProfileFields } from '../api/hooks';
import { navigate } from '../state/route';
import { formatDateTime } from '../utils/format';

const SENSITIVITY_LABELS: Record<string, string> = {
  public: '公开',
  private: '私密',
  secret: '机密',
};

const FIELD_STATUS_META: Record<string, { label: string; color?: string }> = {
  confirmed: { label: '已确认', color: 'success' },
  pending: { label: '待确认', color: 'geekblue' },
  unconfirmed: { label: '未设置' },
  superseded: { label: '已替代' },
};

function EditFieldModal({
  field,
  onClose,
}: {
  field: ProfileField;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [value, setValue] = useState('');
  const [sensitivity, setSensitivity] = useState<SensitivityLevel>(
    (field.sensitivity as SensitivityLevel) || 'public',
  );
  const [expiresAt, setExpiresAt] = useState(field.expires_at ?? '');
  const [errorText, setErrorText] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const save = async () => {
    const trimmed = value.trim();
    if (!trimmed) {
      setErrorText('请输入新的字段值');
      return;
    }
    const expiresTrimmed = expiresAt.trim();
    if (expiresTrimmed && Number.isNaN(Date.parse(expiresTrimmed))) {
      setErrorText('有效期格式应为可解析的 ISO 时间（例如 2027-03-01T00:00:00+08:00）');
      return;
    }
    if (submitting) return;
    setSubmitting(true);
    setErrorText(null);
    try {
      const res = await getBridge().patchProfileField(field.field_id, {
        value: trimmed,
        expected_revision: field.version,
        sensitivity,
        ...(expiresTrimmed ? { expires_at: expiresTrimmed } : {}),
      });
      if (res.ok) {
        message.success(`字段 ${res.data.field_key} 已更新为版本 v${res.data.version}`);
        invalidateResumeQueries(qc);
        onClose();
        return;
      }
      const err = new ApiClientError(res.status, res.error);
      if (res.error.code === 'VERSION_CONFLICT') {
        setErrorText(
          `${describeApiError(err)}（期望版本 v${field.version}，当前值未被覆盖，列表已刷新）`,
        );
        invalidateResumeQueries(qc);
      } else {
        setErrorText(describeApiError(err));
      }
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      open
      title={`修订字段：${field.field_key}`}
      width={540}
      onCancel={onClose}
      okText="保存修订"
      cancelText="取消"
      confirmLoading={submitting}
      onOk={() => void save()}
      maskClosable={!submitting}
    >
      <div className="ag-kv">
        <span className="k">字段位置</span>
        <span className="v ag-mono">
          {field.entity_key}.{field.field_key}
        </span>
      </div>
      <div className="ag-kv">
        <span className="k">当前版本</span>
        <span className="v ag-mono">v{field.version}</span>
      </div>
      <div className="ag-kv" style={{ marginBottom: 12 }}>
        <span className="k">当前值（脱敏）</span>
        <span className="v ag-mono">{field.masked_value ?? '未设置'}</span>
      </div>

      <div className="ag-field-block" style={{ marginBottom: 12 }}>
        <label htmlFor="profile-edit-value">新的字段值</label>
        <Input.TextArea
          id="profile-edit-value"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          placeholder={
            field.masked_value === '[SENSITIVE_MASKED]'
              ? '当前值已加密脱敏，请输入新的完整值进行修订'
              : '请输入新的字段值'
          }
          autoSize={{ minRows: 2, maxRows: 5 }}
          maxLength={4000}
        />
      </div>

      <div className="ag-inline-fields" style={{ marginBottom: 8 }}>
        <div className="ag-field-block">
          <label htmlFor="profile-edit-sensitivity">敏感级别</label>
          <Select<SensitivityLevel>
            id="profile-edit-sensitivity"
            value={sensitivity}
            onChange={setSensitivity}
            options={[
              { value: 'public', label: '公开（可检索明文摘要）' },
              { value: 'private', label: '私密（加密保存并脱敏）' },
              { value: 'secret', label: '机密（加密保存并脱敏）' },
            ]}
          />
        </div>
        <div className="ag-field-block">
          <label htmlFor="profile-edit-expires">有效期（可选）</label>
          <Input
            id="profile-edit-expires"
            value={expiresAt}
            onChange={(event) => setExpiresAt(event.target.value)}
            placeholder="如 2027-03-01T00:00:00+08:00"
          />
        </div>
      </div>
      <div className="ag-hint">
        修订采用乐观锁：若字段版本已被其他操作更新，保存会返回 409 版本冲突且不会覆盖最新值。
      </div>
      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ marginTop: 12 }} />
      ) : null}
    </Modal>
  );
}

export function ProfilePage() {
  const fieldsQuery = useProfileFields();
  const [search, setSearch] = useState('');
  const [entityFilter, setEntityFilter] = useState<string>('');
  const [editingField, setEditingField] = useState<ProfileField | null>(null);

  const fields = fieldsQuery.data?.items ?? [];
  const entityOptions = useMemo(() => {
    const entities = [...new Set(fields.map((field) => field.entity_key))];
    return entities.map((entity) => ({ value: entity, label: entity }));
  }, [fields]);

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return fields.filter((field) => {
      if (entityFilter && field.entity_key !== entityFilter) return false;
      if (!needle) return true;
      return `${field.entity_key}.${field.field_key}`.toLowerCase().includes(needle);
    });
  }, [fields, entityFilter, search]);

  const columns: TableProps<ProfileField>['columns'] = [
    {
      title: '实体 / 字段',
      key: 'field',
      width: '24%',
      render: (_value, row) => (
        <div>
          <div className="ag-task-cell-title">{row.field_key}</div>
          <div className="ag-task-cell-id">{row.entity_key}</div>
        </div>
      ),
    },
    {
      title: '脱敏值',
      key: 'masked_value',
      render: (_value, row) =>
        row.masked_value ? (
          <span className="ag-mono">{row.masked_value}</span>
        ) : (
          <span className="ag-muted">未设置</span>
        ),
    },
    {
      title: '敏感级别',
      key: 'sensitivity',
      width: 96,
      render: (_value, row) => (
        <Tag bordered={false} color={row.sensitivity === 'public' ? undefined : 'purple'}>
          {SENSITIVITY_LABELS[row.sensitivity] ?? row.sensitivity}
        </Tag>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 96,
      render: (_value, row) => {
        const meta = FIELD_STATUS_META[row.status] ?? { label: row.status };
        return (
          <Tag bordered={false} color={meta.color} style={{ marginInlineEnd: 0 }}>
            {meta.label}
          </Tag>
        );
      },
    },
    {
      title: '版本',
      key: 'version',
      width: 66,
      align: 'right',
      render: (_value, row) => <span className="ag-mono">v{row.version}</span>,
    },
    {
      title: '更新时间',
      key: 'updated_at',
      width: 156,
      render: (_value, row) => formatDateTime(row.updated_at),
    },
    {
      title: '',
      key: 'action',
      width: 84,
      align: 'right',
      render: (_value, row) => (
        <Button
          size="small"
          type="link"
          icon={<EditOutlined />}
          style={{ paddingInline: 0 }}
          onClick={() => setEditingField(row)}
        >
          修订
        </Button>
      ),
    },
  ];

  return (
    <>
      <PageHeader
        title="个人档案"
        subtitle="已确认的个人事实、教育经历与偏好字段；修订使用乐观锁，过期版本会被拒绝且不会覆盖最新值。"
        actions={
          <Button
            icon={<ReloadOutlined />}
            onClick={() => void fieldsQuery.refetch()}
            loading={fieldsQuery.isFetching && !fieldsQuery.isLoading}
          >
            刷新
          </Button>
        }
      />

      <div className="ag-panel ag-table-card">
        <div className="ag-table-toolbar">
          <Input
            allowClear
            placeholder="筛选字段名，例如 phone / university"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            style={{ width: 260 }}
          />
          <Select
            allowClear
            placeholder="全部分组"
            value={entityFilter || undefined}
            onChange={(value) => setEntityFilter(value ?? '')}
            options={entityOptions}
            style={{ width: 160 }}
          />
          <span className="ag-muted" style={{ marginLeft: 'auto', fontSize: 11.5 }}>
            共 {filtered.length} / {fields.length} 个字段 · 敏感字段仅显示脱敏占位
          </span>
        </div>

        {fieldsQuery.isLoading && !fieldsQuery.data ? (
          <div style={{ padding: 16 }}>
            <Skeleton active paragraph={{ rows: 5 }} />
          </div>
        ) : fieldsQuery.error && !fieldsQuery.data ? (
          <div style={{ padding: 16 }}>
            <Alert
              type="error"
              showIcon
              message="无法加载个人档案"
              description={describeApiError(fieldsQuery.error)}
            />
          </div>
        ) : (
          <Table<ProfileField>
            rowKey="field_id"
            size="small"
            pagination={false}
            loading={fieldsQuery.isFetching}
            columns={columns}
            dataSource={filtered}
            locale={{
              emptyText: fields.length === 0 ? (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description="尚未确认任何档案字段，请先在「我的简历」上传并确认简历。"
                >
                  <Button type="primary" onClick={() => navigate('resumes')}>
                    前往我的简历
                  </Button>
                </Empty>
              ) : (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有符合条件的字段" />
              ),
            }}
          />
        )}
      </div>

      {editingField ? (
        <EditFieldModal
          key={`${editingField.field_id}-${editingField.version}`}
          field={editingField}
          onClose={() => setEditingField(null)}
        />
      ) : null}
    </>
  );
}
