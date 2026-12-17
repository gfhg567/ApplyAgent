import { useMemo, useState } from 'react';
import {
  Alert,
  App,
  Button,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Skeleton,
  Table,
  Tag,
} from 'antd';
import type { TableProps } from 'antd';
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type {
  MemoryEntry,
  RememberScope,
  SensitivityLevel,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { invalidateMemoryQueries, useMemoriesList } from '../api/hooks';
import { formatDateTime, shortId } from '../utils/format';
import { displayValue, isMaskedValue } from '../utils/display';

const KIND_LABELS: Record<string, string> = {
  profile: '个人事实',
  private: '私密资料',
  preference: '求职偏好',
  semantic: '语义记忆',
  episodic: '任务记忆',
};

const STATUS_META: Record<string, { label: string; color?: string }> = {
  confirmed: { label: '已确认', color: 'success' },
  conflict: { label: '冲突待确认', color: 'warning' },
  pending: { label: '待确认', color: 'geekblue' },
  superseded: { label: '已被替代' },
};

const SCOPE_LABELS: Record<string, string> = {
  task_only: '仅本次任务',
  job_scope: '仅当前岗位',
  profile: '长期（个人）',
};

const SENSITIVITY_LABELS: Record<string, string> = {
  public: '公开',
  private: '私密',
  secret: '机密',
};

interface NewMemoryFormValues {
  mem_key: string;
  kind: 'profile' | 'private' | 'preference' | 'semantic' | 'episodic';
  value: string;
  scope_type: RememberScope;
  scope_id: string;
  sensitivity: SensitivityLevel;
  expires_at?: string;
}

function NewMemoryModal({ onClose }: { onClose: () => void }) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [form] = Form.useForm<NewMemoryFormValues>();
  const scopeType = Form.useWatch('scope_type', form) ?? 'profile';
  const [errorText, setErrorText] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const submit = async () => {
    if (submitting) return;
    let values: NewMemoryFormValues;
    try {
      values = await form.validateFields();
    } catch {
      return;
    }
    const expiresAt = values.expires_at?.trim() ?? '';
    if (expiresAt && Number.isNaN(Date.parse(expiresAt))) {
      setErrorText('有效期格式应为可解析的 ISO 时间（例如 2027-03-01T00:00:00+08:00）');
      return;
    }
    setSubmitting(true);
    setErrorText(null);
    try {
      const res = await getBridge().createMemory({
        mem_key: values.mem_key.trim(),
        kind: values.kind,
        value: values.value.trim(),
        scope_type: values.scope_type,
        scope_id: values.scope_type === 'profile' ? 'global' : values.scope_id.trim(),
        sensitivity: values.sensitivity,
        ...(expiresAt ? { expires_at: expiresAt } : {}),
      });
      if (!res.ok) {
        setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      invalidateMemoryQueries(qc);
      if (res.data.outcome === 'conflict') {
        message.warning('检测到同作用域冲突：已保存候选值，请在列表中确认「接受新值」或「保留旧值」');
      } else if (res.data.outcome === 'identical_noop') {
        message.info('已存在完全相同的记忆，未重复写入');
      } else {
        message.success('记忆已保存');
      }
      onClose();
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      open
      title="新建记忆"
      width={580}
      onCancel={onClose}
      okText="保存记忆"
      cancelText="取消"
      confirmLoading={submitting}
      onOk={() => void submit()}
      maskClosable={!submitting}
    >
      <Form<NewMemoryFormValues>
        form={form}
        layout="vertical"
        requiredMark={false}
        initialValues={{
          kind: 'preference',
          scope_type: 'profile',
          scope_id: 'global',
          sensitivity: 'public',
        }}
        onValuesChange={() => setErrorText(null)}
      >
        <div className="ag-form-grid">
          <Form.Item
            name="mem_key"
            label="记忆键（mem_key）"
            rules={[{ required: true, message: '请输入记忆键' }]}
          >
            <Input id="memory-new-key" placeholder="例如 preferred_city / self_intro" maxLength={120} />
          </Form.Item>
          <Form.Item name="kind" label="记忆类型" rules={[{ required: true }]}>
            <Select
              id="memory-new-kind"
              options={[
                { value: 'profile', label: '个人事实' },
                { value: 'preference', label: '求职偏好' },
                { value: 'semantic', label: '语义记忆' },
                { value: 'private', label: '私密资料' },
                { value: 'episodic', label: '任务记忆' },
              ]}
            />
          </Form.Item>
        </div>

        <Form.Item
          name="value"
          label="记忆值"
          rules={[{ required: true, message: '请输入记忆值' }]}
        >
          <Input.TextArea
            id="memory-new-value"
            autoSize={{ minRows: 2, maxRows: 5 }}
            maxLength={4000}
            placeholder="私密和机密内容会加密保存，列表中不显示具体内容"
          />
        </Form.Item>

        <div className="ag-form-grid">
          <Form.Item name="scope_type" label="作用域类型" rules={[{ required: true }]}>
            <Select
              id="memory-new-scope-type"
              onChange={(value: RememberScope) => {
                if (value === 'profile') form.setFieldsValue({ scope_id: 'global' });
              }}
              options={[
                { value: 'profile', label: '长期（个人档案）' },
                { value: 'job_scope', label: '仅当前岗位' },
                { value: 'task_only', label: '仅本次任务' },
              ]}
            />
          </Form.Item>
          <Form.Item
            name="scope_id"
            label="作用域 ID"
            rules={[{ required: true, message: '请输入作用域 ID' }]}
          >
            <Input
              id="memory-new-scope-id"
              disabled={scopeType === 'profile'}
              placeholder={scopeType === 'profile' ? 'global' : '例如 job-xxx 或 task-xxx'}
              maxLength={120}
            />
          </Form.Item>
        </div>

        <div className="ag-form-grid">
          <Form.Item name="sensitivity" label="敏感级别" rules={[{ required: true }]}>
            <Select
              id="memory-new-sensitivity"
              options={[
                { value: 'public', label: '普通（可以检索和显示）' },
                { value: 'private', label: '私密（加密保存，不显示）' },
                { value: 'secret', label: '机密（加密保存，不显示）' },
              ]}
            />
          </Form.Item>
          <Form.Item name="expires_at" label="有效期（可选）">
            <Input
              id="memory-new-expires"
              placeholder="如 2027-03-01T00:00:00+08:00"
            />
          </Form.Item>
        </div>
      </Form>
      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ marginTop: 4 }} />
      ) : null}
    </Modal>
  );
}

function EditMemoryModal({
  entry,
  onClose,
}: {
  entry: MemoryEntry;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [value, setValue] = useState('');
  const [expiresAt, setExpiresAt] = useState(entry.expires_at ?? '');
  const [errorText, setErrorText] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const save = async () => {
    const trimmed = value.trim();
    if (!trimmed) {
      setErrorText('请输入新的记忆值');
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
      const res = await getBridge().patchMemory(entry.id, {
        expected_revision: entry.version,
        value: trimmed,
        ...(expiresTrimmed ? { expires_at: expiresTrimmed } : {}),
      });
      if (res.ok) {
        message.success('记忆已更新并刷新检索索引');
        invalidateMemoryQueries(qc);
        onClose();
        return;
      }
      const err = new ApiClientError(res.status, res.error);
      if (res.error.code === 'VERSION_CONFLICT') {
        setErrorText(`${describeApiError(err)}（期望版本 v${entry.version}，列表已刷新）`);
        invalidateMemoryQueries(qc);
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
      title={`编辑记忆：${entry.mem_key}`}
      width={540}
      onCancel={onClose}
      okText="保存修改"
      cancelText="取消"
      confirmLoading={submitting}
      onOk={() => void save()}
      maskClosable={!submitting}
    >
      <div className="ag-kv">
        <span className="k">记忆 ID</span>
        <span className="v ag-mono">{entry.id}</span>
      </div>
      <div className="ag-kv">
        <span className="k">作用域</span>
        <span className="v">
          {SCOPE_LABELS[entry.scope_type] ?? entry.scope_type} · {entry.scope_id}
        </span>
      </div>
      <div className="ag-kv">
        <span className="k">当前版本</span>
        <span className="v ag-mono">v{entry.version}</span>
      </div>
      <div className="ag-kv" style={{ marginBottom: 12 }}>
        <span className="k">当前内容</span>
        <span className="v">{displayValue(entry.masked_value)}</span>
      </div>
      <div className="ag-field-block" style={{ marginBottom: 12 }}>
        <label htmlFor="memory-edit-value">新的记忆值</label>
        <Input.TextArea
          id="memory-edit-value"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          autoSize={{ minRows: 2, maxRows: 5 }}
          maxLength={4000}
          placeholder="请输入新的完整值（私密/机密内容会重新加密）"
        />
      </div>
      <div className="ag-field-block">
        <label htmlFor="memory-edit-expires">有效期（可选）</label>
        <Input
          id="memory-edit-expires"
          value={expiresAt}
          onChange={(event) => setExpiresAt(event.target.value)}
          placeholder="如 2027-03-01T00:00:00+08:00"
        />
      </div>
      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ marginTop: 12 }} />
      ) : null}
    </Modal>
  );
}

export function MemoriesPage() {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [searchInput, setSearchInput] = useState('');
  const [q, setQ] = useState('');
  const [kind, setKind] = useState('');
  const [status, setStatus] = useState('');
  const [cursors, setCursors] = useState<Array<string | null>>([null]);
  const [creating, setCreating] = useState(false);
  const [editingEntry, setEditingEntry] = useState<MemoryEntry | null>(null);
  const [resolving, setResolving] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);

  const usingSearch = q.trim().length > 0;
  const cursor = cursors[cursors.length - 1] ?? null;

  const params = useMemo(
    () =>
      usingSearch
        ? { q: q.trim(), limit: 50 }
        : {
            kind: kind || undefined,
            status: status || undefined,
            limit: 50,
            cursor: cursor ?? undefined,
          },
    [usingSearch, q, kind, status, cursor],
  );

  const listQuery = useMemoriesList(params);
  const items = listQuery.data?.items ?? [];
  const hasNext = Boolean(listQuery.data?.next_cursor) && !usingSearch;

  const runSearch = (value: string) => {
    const trimmed = value.trim();
    setSearchInput(value);
    setQ(trimmed);
    setCursors([null]);
  };

  const resolveConflict = async (entry: MemoryEntry, acceptNew: boolean) => {
    if (resolving) return;
    setResolving(`${entry.id}:${acceptNew ? 'accept' : 'reject'}`);
    try {
      const res = await getBridge().patchMemory(entry.id, {
        expected_revision: entry.version,
        accept_conflict: acceptNew,
      });
      if (res.ok) {
        message.success(acceptNew ? '已接受新值，旧值已标记为被替代' : '已保留旧值，冲突候选已标记为被替代');
        invalidateMemoryQueries(qc);
      } else {
        message.error(describeApiError(new ApiClientError(res.status, res.error)));
        invalidateMemoryQueries(qc);
      }
    } catch (exc) {
      message.error(describeApiError(exc));
    } finally {
      setResolving(null);
    }
  };

  const deleteMemory = async (entry: MemoryEntry) => {
    if (deleting) return;
    setDeleting(entry.id);
    try {
      const res = await getBridge().deleteMemory(entry.id);
      if (res.ok) {
        message.success(`已删除记忆 ${entry.mem_key}`);
        invalidateMemoryQueries(qc);
      } else {
        message.error(describeApiError(new ApiClientError(res.status, res.error)));
        invalidateMemoryQueries(qc);
      }
    } catch (exc) {
      message.error(describeApiError(exc));
    } finally {
      setDeleting(null);
    }
  };

  const columns: TableProps<MemoryEntry>['columns'] = [
    {
      title: '记忆键',
      key: 'mem_key',
      width: '17%',
      render: (_value, row) => (
        <div>
          <div className="ag-task-cell-title">{row.mem_key}</div>
          <div className="ag-task-cell-id" title={row.source_ref}>
            {shortId(row.source_ref, 14)}
          </div>
        </div>
      ),
    },
    {
      title: '类型',
      dataIndex: 'kind',
      width: 92,
      render: (value: string) => (
        <Tag bordered={false}>{KIND_LABELS[value] ?? value}</Tag>
      ),
    },
    {
      title: '内容',
      key: 'value',
      render: (_value, row) => (
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, maxWidth: '100%' }}>
          {isMaskedValue(row.masked_value) ? (
            <Tag bordered={false} color="purple" style={{ marginInlineEnd: 0 }}>
              已加密保存
            </Tag>
          ) : (
            <span>{displayValue(row.masked_value)}</span>
          )}
        </span>
      ),
    },
    {
      title: '作用域',
      key: 'scope',
      width: 150,
      render: (_value, row) => (
        <div>
          <div style={{ fontSize: 12 }}>{SCOPE_LABELS[row.scope_type] ?? row.scope_type}</div>
          <div className="ag-task-cell-id">{row.scope_id}</div>
        </div>
      ),
    },
    {
      title: '敏感级别',
      key: 'sensitivity',
      width: 86,
      render: (_value, row) => (
        <Tag bordered={false} color={row.sensitivity === 'public' ? undefined : 'purple'}>
          {SENSITIVITY_LABELS[row.sensitivity] ?? row.sensitivity}
        </Tag>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 108,
      render: (_value, row) => {
        const meta = STATUS_META[row.status] ?? { label: row.status };
        return (
          <Tag bordered={false} color={meta.color} style={{ marginInlineEnd: 0 }}>
            {meta.label}
          </Tag>
        );
      },
    },
    {
      title: '版本 / 更新',
      key: 'version',
      width: 132,
      render: (_value, row) => (
        <div>
          <span className="ag-mono">v{row.version}</span>
          <div className="ag-task-cell-id">{formatDateTime(row.updated_at)}</div>
        </div>
      ),
    },
    {
      title: '',
      key: 'action',
      width: 196,
      align: 'right',
      render: (_value, row) => (
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 4, flexWrap: 'wrap' }}>
          {row.status === 'conflict' ? (
            <>
              <Button
                size="small"
                type="primary"
                loading={resolving === `${row.id}:accept`}
                disabled={resolving !== null}
                onClick={() => void resolveConflict(row, true)}
              >
                接受新值
              </Button>
              <Button
                size="small"
                loading={resolving === `${row.id}:reject`}
                disabled={resolving !== null}
                onClick={() => void resolveConflict(row, false)}
              >
                保留旧值
              </Button>
            </>
          ) : (
            <Button size="small" onClick={() => setEditingEntry(row)}>
              编辑
            </Button>
          )}
          <Popconfirm
            title="删除该记忆？"
            description="删除后会从检索索引中移除且不再被后续任务使用；已提交到外部网站的数据无法撤回。"
            okText="确认删除"
            cancelText="取消"
            onConfirm={() => void deleteMemory(row)}
          >
            <Button size="small" danger loading={deleting === row.id}>
              删除
            </Button>
          </Popconfirm>
        </div>
      ),
    },
  ];

  return (
    <>
      <PageHeader
        title="AI 记忆"
        subtitle="管理已确认的个人信息、求职偏好和任务中保存的回答；支持搜索、修改、冲突处理和删除。"
        actions={
          <>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => void listQuery.refetch()}
              loading={listQuery.isFetching && !listQuery.isLoading}
            >
              刷新
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreating(true)}>
              新建记忆
            </Button>
          </>
        }
      />

      <div className="ag-panel ag-table-card">
        <div className="ag-table-toolbar" style={{ flexWrap: 'wrap' }}>
          <Input.Search
            allowClear
            value={searchInput}
            onChange={(event) => {
              setSearchInput(event.target.value);
              if (!event.target.value) runSearch('');
            }}
            onSearch={runSearch}
            placeholder="搜索已保存的内容，例如 分布式 / 2027-03-01"
            style={{ width: 300 }}
            enterButton="搜索"
          />
          <Select
            value={kind}
            disabled={usingSearch}
            onChange={(value) => {
              setKind(value);
              setCursors([null]);
            }}
            style={{ width: 140 }}
            options={[
              { value: '', label: '全部类型' },
              { value: 'profile', label: '个人事实' },
              { value: 'preference', label: '求职偏好' },
              { value: 'semantic', label: '语义记忆' },
              { value: 'private', label: '私密资料' },
              { value: 'episodic', label: '任务记忆' },
            ]}
          />
          <Select
            value={status}
            disabled={usingSearch}
            onChange={(value) => {
              setStatus(value);
              setCursors([null]);
            }}
            style={{ width: 150 }}
            options={[
              { value: '', label: '全部状态' },
              { value: 'confirmed', label: '已确认' },
              { value: 'conflict', label: '冲突待确认' },
              { value: 'pending', label: '待确认' },
              { value: 'superseded', label: '已被替代' },
            ]}
          />
          <span className="ag-muted" style={{ marginLeft: 'auto', fontSize: 11.5 }}>
            {usingSearch ? `搜索「${q}」命中 ${items.length} 条` : `本页 ${items.length} 条`}
          </span>
        </div>

        {listQuery.isLoading && !listQuery.data ? (
          <div style={{ padding: 16 }}>
            <Skeleton active paragraph={{ rows: 5 }} />
          </div>
        ) : listQuery.error && !listQuery.data ? (
          <div style={{ padding: 16 }}>
            <Alert
              type="error"
              showIcon
              message="无法加载记忆列表"
              description={describeApiError(listQuery.error)}
            />
          </div>
        ) : (
          <Table<MemoryEntry>
            rowKey="id"
            size="small"
            pagination={false}
            loading={listQuery.isFetching}
            columns={columns}
            dataSource={items}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description={
                    usingSearch
                      ? '没有匹配该关键词的记忆'
                      : '暂无记忆。人工回答时选择「长期保存」，或在右上角手动新建。'
                  }
                />
              ),
            }}
          />
        )}

        <div className="ag-table-footer">
          <span>
            {usingSearch
              ? '按关键词搜索全部已保存内容（不受分页和筛选影响）'
              : `第 ${cursors.length} 页 · 每页最多 50 条${listQuery.data?.next_cursor === null ? ' · 已到末页' : ''}`}
          </span>
          <span className="ag-table-footer-spacer" />
          <Button
            size="small"
            disabled={usingSearch || cursors.length <= 1}
            onClick={() => setCursors((prev) => (prev.length > 1 ? prev.slice(0, -1) : prev))}
          >
            上一页
          </Button>
          <Button
            size="small"
            disabled={!hasNext}
            onClick={() => {
              const next = listQuery.data?.next_cursor;
              if (next) setCursors((prev) => [...prev, next]);
            }}
          >
            下一页
          </Button>
        </div>
      </div>

      {creating ? <NewMemoryModal onClose={() => setCreating(false)} /> : null}
      {editingEntry ? (
        <EditMemoryModal
          key={`${editingEntry.id}-${editingEntry.version}`}
          entry={editingEntry}
          onClose={() => setEditingEntry(null)}
        />
      ) : null}
    </>
  );
}
