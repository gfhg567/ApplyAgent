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
  SensitivityLevel,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { invalidateMemoryQueries, useMemoriesList } from '../api/hooks';
import { formatDateTime } from '../utils/format';
import { FIELD_LABELS, displayValue, isMaskedValue } from '../utils/display';

const KIND_LABELS: Record<string, string> = {
  profile: '个人信息',
  private: '私密资料',
  preference: '求职偏好',
  semantic: '常用信息',
  episodic: '任务记录',
};

const STATUS_META: Record<string, { label: string; color?: string }> = {
  confirmed: { label: '已确认', color: 'success' },
  conflict: { label: '冲突待确认', color: 'warning' },
  pending: { label: '待确认', color: 'geekblue' },
  superseded: { label: '已被替代' },
};

const SENSITIVITY_LABELS: Record<string, string> = {
  public: '普通',
  private: '私密（加密）',
  secret: '机密（加密）',
};

const EXTRA_MEMORY_LABELS: Record<string, string> = {
  self_intro: '自我介绍',
};

const MEMORY_NAME_OPTIONS = Object.entries(FIELD_LABELS)
  .filter(([key]) => key !== 'resume_file' && key !== 'photo' && !key.startsWith('family_'))
  .map(([value, label]) => ({ value, label }));

function memoryDisplayName(memKey: string): string {
  if (FIELD_LABELS[memKey]) return FIELD_LABELS[memKey];
  if (EXTRA_MEMORY_LABELS[memKey]) return EXTRA_MEMORY_LABELS[memKey];
  if (memKey.includes(':')) return '任务补充回答';
  return '其他信息';
}

function memorySourceLabel(sourceRef: string | null | undefined): string {
  if (!sourceRef) return '已保存的信息';
  if (sourceRef.startsWith('human_answer')) return '来自任务中补充的回答';
  if (sourceRef.startsWith('profile:')) return '来自个人档案';
  if (sourceRef.startsWith('resume')) return '来自简历解析';
  if (sourceRef.startsWith('api:')) return '手动添加';
  return '已保存的信息';
}

function memoryScopeLabel(entry: MemoryEntry): string {
  if (entry.scope_type === 'profile') return '长期保存（个人资料）';
  if (entry.scope_type === 'job_scope') return '仅当前岗位';
  if (entry.scope_type === 'task_only') return '仅本次任务';
  return '已保存的信息';
}

interface NewMemoryFormValues {
  mem_key: string;
  kind: 'profile' | 'private' | 'preference' | 'semantic' | 'episodic';
  value: string;
  sensitivity: SensitivityLevel;
  expires_at?: string;
}

function NewMemoryModal({ onClose }: { onClose: () => void }) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [form] = Form.useForm<NewMemoryFormValues>();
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
      setErrorText('请填写正确的日期，例如 2027-03-01');
      return;
    }
    setSubmitting(true);
    setErrorText(null);
    try {
      const res = await getBridge().createMemory({
        mem_key: values.mem_key,
        kind: values.kind,
        value: values.value.trim(),
        scope_type: 'profile',
        scope_id: 'global',
        sensitivity: values.sensitivity,
        ...(expiresAt ? { expires_at: expiresAt } : {}),
      });
      if (!res.ok) {
        setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      invalidateMemoryQueries(qc);
      if (res.data.outcome === 'conflict') {
        message.warning('这条信息之前保存过不同的内容，已放进待确认列表，请选择「接受新值」或「保留旧值」');
      } else if (res.data.outcome === 'identical_noop') {
        message.info('已经保存过完全相同的内容，没有重复保存');
      } else {
        message.success('已保存');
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
      title="添加常用信息"
      width={560}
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
          sensitivity: 'public',
        }}
        onValuesChange={() => setErrorText(null)}
      >
        <div className="ag-form-grid">
          <Form.Item
            name="mem_key"
            label="信息名称"
            rules={[{ required: true, message: '请选择要保存的信息' }]}
          >
            <Select
              id="memory-new-key"
              showSearch
              optionFilterProp="label"
              placeholder="请选择要保存的信息"
              options={MEMORY_NAME_OPTIONS}
            />
          </Form.Item>
          <Form.Item name="kind" label="分类" rules={[{ required: true }]}>
            <Select
              id="memory-new-kind"
              options={[
                { value: 'profile', label: '个人信息' },
                { value: 'preference', label: '求职偏好' },
                { value: 'semantic', label: '常用信息' },
                { value: 'private', label: '私密资料' },
                { value: 'episodic', label: '任务记录' },
              ]}
            />
          </Form.Item>
        </div>

        <Form.Item
          name="value"
          label="内容"
          rules={[{ required: true, message: '请输入要保存的内容' }]}
        >
          <Input.TextArea
            id="memory-new-value"
            autoSize={{ minRows: 2, maxRows: 5 }}
            maxLength={4000}
            placeholder="例如：熟悉分布式系统与后端开发；私密和机密内容会加密保存，列表里不显示"
          />
        </Form.Item>

        <div className="ag-form-grid">
          <Form.Item name="sensitivity" label="保存方式" rules={[{ required: true }]}>
            <Select
              id="memory-new-sensitivity"
              options={[
                { value: 'public', label: '普通（可以直接显示和搜索）' },
                { value: 'private', label: '私密（加密保存，不显示）' },
                { value: 'secret', label: '机密（加密保存，不显示）' },
              ]}
            />
          </Form.Item>
          <Form.Item name="expires_at" label="有效期（可选）">
            <Input
              id="memory-new-expires"
              placeholder="留空表示长期有效，例如 2027-03-01"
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
  const displayName = memoryDisplayName(entry.mem_key);

  const save = async () => {
    const trimmed = value.trim();
    if (!trimmed) {
      setErrorText('请输入新的内容');
      return;
    }
    const expiresTrimmed = expiresAt.trim();
    if (expiresTrimmed && Number.isNaN(Date.parse(expiresTrimmed))) {
      setErrorText('请填写正确的日期，例如 2027-03-01');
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
        message.success('已更新');
        invalidateMemoryQueries(qc);
        onClose();
        return;
      }
      const err = new ApiClientError(res.status, res.error);
      if (res.error.code === 'VERSION_CONFLICT') {
        setErrorText(`${describeApiError(err)}，列表已刷新。`);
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
      title={`编辑「${displayName}」`}
      width={540}
      onCancel={onClose}
      okText="保存修改"
      cancelText="取消"
      confirmLoading={submitting}
      onOk={() => void save()}
      maskClosable={!submitting}
    >
      <div className="ag-kv">
        <span className="k">信息名称</span>
        <span className="v">{displayName}</span>
      </div>
      <div className="ag-kv">
        <span className="k">保存范围</span>
        <span className="v">{memoryScopeLabel(entry)}</span>
      </div>
      <div className="ag-kv" style={{ marginBottom: 12 }}>
        <span className="k">当前内容</span>
        <span className="v">{displayValue(entry.masked_value)}</span>
      </div>
      <div className="ag-field-block" style={{ marginBottom: 12 }}>
        <label htmlFor="memory-edit-value">新的内容</label>
        <Input.TextArea
          id="memory-edit-value"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          autoSize={{ minRows: 2, maxRows: 5 }}
          maxLength={4000}
          placeholder="请输入新的内容（私密、机密内容会重新加密保存）"
        />
      </div>
      <div className="ag-field-block">
        <label htmlFor="memory-edit-expires">有效期（可选）</label>
        <Input
          id="memory-edit-expires"
          value={expiresAt}
          onChange={(event) => setExpiresAt(event.target.value)}
          placeholder="留空表示长期有效，例如 2027-03-01"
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
        message.success(acceptNew ? '已使用新内容，旧内容不再使用' : '已保留旧内容，新的候选已作废');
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
        message.success(`已删除「${memoryDisplayName(entry.mem_key)}」`);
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
      title: '信息',
      key: 'name',
      width: 180,
      render: (_value, row) => {
        const meta = STATUS_META[row.status] ?? { label: row.status };
        return (
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <span className="ag-task-cell-title">{memoryDisplayName(row.mem_key)}</span>
              <Tag bordered={false} color={meta.color} style={{ marginInlineEnd: 0 }}>
                {meta.label}
              </Tag>
            </div>
            <div className="ag-task-cell-id">
              {KIND_LABELS[row.kind] ?? '已保存信息'} · {memorySourceLabel(row.source_ref)}
            </div>
          </div>
        );
      },
    },
    {
      title: '内容',
      key: 'value',
      render: (_value, row) => (
        <span
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 6,
            maxWidth: '100%',
            whiteSpace: 'pre-wrap',
            wordBreak: 'break-word',
          }}
        >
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
      title: '保存范围',
      key: 'scope',
      width: 130,
      render: (_value, row) => (
        <div>
          <div style={{ fontSize: 12 }}>{memoryScopeLabel(row)}</div>
          <div className="ag-task-cell-id">
            {SENSITIVITY_LABELS[row.sensitivity] ?? row.sensitivity}
          </div>
          <div className="ag-task-cell-id">{formatDateTime(row.updated_at)}</div>
        </div>
      ),
    },
    {
      title: '',
      key: 'action',
      width: 140,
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
            title="删除这条已保存的信息？"
            description="删除后不会再被后续任务使用；已经提交到网站的内容无法撤回。"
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
        subtitle="每次投递中你补充回答的信息会自动记录在这里，后续投递会继续使用，平台会越来越了解你；也可以搜索、修改或删除。"
        actions={
          <>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => void listQuery.refetch()}
              loading={listQuery.isFetching && !listQuery.isLoading}
            >
              刷新
            </Button>
            <Button icon={<PlusOutlined />} onClick={() => setCreating(true)}>
              手动添加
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
            placeholder="搜索已保存的内容，例如 深圳 / 2027-03-01"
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
              { value: '', label: '全部分类' },
              { value: 'profile', label: '个人信息' },
              { value: 'preference', label: '求职偏好' },
              { value: 'semantic', label: '常用信息' },
              { value: 'private', label: '私密资料' },
              { value: 'episodic', label: '任务记录' },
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
              message="无法加载已保存的信息"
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
                      ? '没有匹配该关键词的信息'
                      : '暂无保存的信息。每次投递中你补充回答后，会自动记录在这里；也可以点右上角手动添加。'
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
