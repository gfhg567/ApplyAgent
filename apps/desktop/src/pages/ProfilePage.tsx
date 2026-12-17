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
import { displayValue, fieldLabel, groupLabel } from '../utils/display';

const SENSITIVITY_LABELS: Record<string, string> = {
  public: '普通',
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
  const label = fieldLabel(field.field_key);

  const save = async () => {
    const trimmed = value.trim();
    if (!trimmed) {
      setErrorText('请输入新的内容');
      return;
    }
    const expiresTrimmed = expiresAt.trim();
    if (expiresTrimmed && Number.isNaN(Date.parse(expiresTrimmed))) {
      setErrorText('有效期格式不正确');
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
        message.success(`已保存「${label}」`);
        invalidateResumeQueries(qc);
        onClose();
        return;
      }
      const err = new ApiClientError(res.status, res.error);
      if (res.error.code === 'VERSION_CONFLICT') {
        setErrorText(
          `${describeApiError(err)}。这条信息刚被其他窗口更新过，本次修改不会覆盖最新内容，列表已刷新。`,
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

  const maskedCurrent = displayValue(field.masked_value);

  return (
    <Modal
      open
      title={`修改「${label}」`}
      width={540}
      onCancel={onClose}
      okText="保存修改"
      cancelText="取消"
      confirmLoading={submitting}
      onOk={() => void save()}
      maskClosable={!submitting}
    >
      <div className="ag-kv">
        <span className="k">所属分类</span>
        <span className="v">{groupLabel(field.entity_key)}</span>
      </div>
      <div className="ag-kv" style={{ marginBottom: 12 }}>
        <span className="k">当前内容</span>
        <span className="v">{maskedCurrent}</span>
      </div>

      <div className="ag-field-block" style={{ marginBottom: 12 }}>
        <label htmlFor="profile-edit-value">新的内容</label>
        <Input.TextArea
          id="profile-edit-value"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          placeholder={
            maskedCurrent.startsWith('已加密')
              ? '当前内容已加密保存，请输入新的完整内容'
              : '请输入新的内容'
          }
          autoSize={{ minRows: 2, maxRows: 5 }}
          maxLength={4000}
        />
      </div>

      <div className="ag-inline-fields" style={{ marginBottom: 8 }}>
        <div className="ag-field-block">
          <label htmlFor="profile-edit-sensitivity">保存方式</label>
          <Select<SensitivityLevel>
            id="profile-edit-sensitivity"
            value={sensitivity}
            onChange={setSensitivity}
            options={[
              { value: 'public', label: '普通内容（可以直接显示）' },
              { value: 'private', label: '私密内容（加密保存，不显示）' },
              { value: 'secret', label: '机密内容（加密保存，不显示）' },
            ]}
          />
        </div>
        <div className="ag-field-block">
          <label htmlFor="profile-edit-expires">有效期（可选）</label>
          <Input
            id="profile-edit-expires"
            value={expiresAt}
            onChange={(event) => setExpiresAt(event.target.value)}
            placeholder="一般留空即可"
          />
        </div>
      </div>
      <div className="ag-hint">
        保存时会自动检查是否已被其他窗口修改，避免覆盖最新内容。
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
    return entities.map((entity) => ({ value: entity, label: groupLabel(entity) }));
  }, [fields]);

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return fields.filter((field) => {
      if (entityFilter && field.entity_key !== entityFilter) return false;
      if (!needle) return true;
      const haystack = [
        fieldLabel(field.field_key),
        groupLabel(field.entity_key),
        field.field_key,
        field.entity_key,
        displayValue(field.masked_value),
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(needle);
    });
  }, [fields, entityFilter, search]);

  const columns: TableProps<ProfileField>['columns'] = [
    {
      title: '信息',
      key: 'field',
      width: '26%',
      render: (_value, row) => (
        <div>
          <div className="ag-task-cell-title">{fieldLabel(row.field_key)}</div>
          <div className="ag-task-cell-id">{groupLabel(row.entity_key)}</div>
        </div>
      ),
    },
    {
      title: '内容',
      key: 'masked_value',
      render: (_value, row) =>
        row.masked_value ? (
          <span>{displayValue(row.masked_value)}</span>
        ) : (
          <span className="ag-muted">未填写</span>
        ),
    },
    {
      title: '保护方式',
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
          修改
        </Button>
      ),
    },
  ];

  return (
    <>
      <PageHeader
        title="个人档案"
        subtitle="这里保存从简历中确认的个人信息、教育经历和求职偏好，填表时会自动使用；修改不会覆盖已更新的内容。"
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
            placeholder="搜索信息，如 手机号、学校、意向城市"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            style={{ width: 260 }}
          />
          <Select
            allowClear
            placeholder="全部分类"
            value={entityFilter || undefined}
            onChange={(value) => setEntityFilter(value ?? '')}
            options={entityOptions}
            style={{ width: 160 }}
          />
          <span className="ag-muted" style={{ marginLeft: 'auto', fontSize: 11.5 }}>
            共 {filtered.length} / {fields.length} 项 · 私密和机密内容会加密保存，不直接显示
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
                  description="还没有个人信息，请先到「我的简历」上传 PDF 并确认识别结果。"
                >
                  <Button type="primary" onClick={() => navigate('resumes')}>
                    前往我的简历
                  </Button>
                </Empty>
              ) : (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有找到符合条件的信息" />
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
