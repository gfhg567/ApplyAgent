import { useEffect, useState } from 'react';
import {
  Alert,
  App,
  Button,
  Empty,
  Form,
  Input,
  Modal,
  Select,
  Skeleton,
  Table,
  Tabs,
  Tag,
} from 'antd';
import type { TableProps } from 'antd';
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type { Company, Job } from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import {
  invalidateRegistryQueries,
  useCompaniesList,
  useJobsList,
} from '../api/hooks';
import { formatDateTime } from '../utils/format';

interface CompanyFormValues {
  name: string;
  category: string;
  industry: string;
  career_url: string;
  group_name?: string;
  ats_hint?: string;
}

interface JobFormValues {
  company_name: string;
  title: string;
  apply_url: string;
  external_id?: string;
  batch_name?: string;
  location?: string;
}

function httpUrlRule(_rule: unknown, value: string | undefined) {
  if (!value) return Promise.resolve();
  try {
    const url = new URL(value);
    if (url.protocol === 'http:' || url.protocol === 'https:') return Promise.resolve();
  } catch {
    // fall through
  }
  return Promise.reject(new Error('请输入 http:// 或 https:// 开头的完整链接'));
}

function CreateCompanyModal({ onClose }: { onClose: () => void }) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [form] = Form.useForm<CompanyFormValues>();
  const [errorText, setErrorText] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const submit = async () => {
    if (submitting) return;
    let values: CompanyFormValues;
    try {
      values = await form.validateFields();
    } catch {
      return;
    }
    setSubmitting(true);
    setErrorText(null);
    try {
      const res = await getBridge().createCompany({
        name: values.name.trim(),
        category: values.category.trim(),
        industry: values.industry.trim(),
        career_url: values.career_url.trim(),
        group_name: values.group_name?.trim() || null,
        ats_hint: values.ats_hint?.trim() || null,
      });
      if (!res.ok) {
        setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      invalidateRegistryQueries(qc);
      message.success(`企业「${res.data.name}」已保存`);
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
      title="新增企业"
      width={580}
      onCancel={onClose}
      okText="保存企业"
      cancelText="取消"
      confirmLoading={submitting}
      onOk={() => void submit()}
      maskClosable={!submitting}
    >
      <Form<CompanyFormValues>
        form={form}
        layout="vertical"
        requiredMark={false}
        onValuesChange={() => setErrorText(null)}
      >
        <div className="ag-form-grid">
          <Form.Item name="name" label="企业名称" rules={[{ required: true, message: '请输入企业名称' }]}>
            <Input id="company-new-name" maxLength={200} placeholder="例如：示例科技" />
          </Form.Item>
          <Form.Item name="group_name" label="集团 / 子公司关系（可选）">
            <Input id="company-new-group" maxLength={200} placeholder="例如：示例集团" />
          </Form.Item>
        </div>
        <div className="ag-form-grid">
          <Form.Item name="category" label="企业性质 / 类别" rules={[{ required: true, message: '请输入类别' }]}>
            <Input id="company-new-category" maxLength={64} placeholder="例如：民企 / 央国企 / 外企" />
          </Form.Item>
          <Form.Item name="industry" label="行业" rules={[{ required: true, message: '请输入行业' }]}>
            <Input id="company-new-industry" maxLength={100} placeholder="例如：互联网 / 金融" />
          </Form.Item>
        </div>
        <Form.Item
          name="career_url"
          label="官方招聘入口"
          rules={[
            { required: true, message: '请输入官方招聘地址' },
            { validator: httpUrlRule },
          ]}
        >
          <Input id="company-new-url" maxLength={1024} placeholder="https://careers.example.com" />
        </Form.Item>
        <Form.Item name="ats_hint" label="ATS 提示（可选）">
          <Input id="company-new-ats" maxLength={64} placeholder="例如：北森 / Moka / 自建（未知可留空）" />
        </Form.Item>
      </Form>
      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ marginTop: 4 }} />
      ) : null}
    </Modal>
  );
}

function ImportJobModal({ onClose }: { onClose: () => void }) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const [form] = Form.useForm<JobFormValues>();
  const [errorText, setErrorText] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const submit = async () => {
    if (submitting) return;
    let values: JobFormValues;
    try {
      values = await form.validateFields();
    } catch {
      return;
    }
    setSubmitting(true);
    setErrorText(null);
    try {
      const res = await getBridge().importJob({
        company_name: values.company_name.trim(),
        title: values.title.trim(),
        apply_url: values.apply_url.trim(),
        external_id: values.external_id?.trim() || null,
        batch_name: values.batch_name?.trim() || null,
        location: values.location?.trim() || null,
      });
      if (!res.ok) {
        setErrorText(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      invalidateRegistryQueries(qc);
      const warning = res.data.duplicate_warning;
      if (warning) {
        message.warning(`岗位已保存，但检测到可能重复投递：${warning.message}`);
      } else {
        message.success('岗位已导入');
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
      title="导入岗位"
      width={580}
      onCancel={onClose}
      okText="导入岗位"
      cancelText="取消"
      confirmLoading={submitting}
      onOk={() => void submit()}
      maskClosable={!submitting}
    >
      <Form<JobFormValues>
        form={form}
        layout="vertical"
        requiredMark={false}
        onValuesChange={() => setErrorText(null)}
      >
        <div className="ag-form-grid">
          <Form.Item name="company_name" label="企业名称" rules={[{ required: true, message: '请输入企业名称' }]}>
            <Input id="job-new-company" maxLength={200} />
          </Form.Item>
          <Form.Item name="title" label="岗位名称" rules={[{ required: true, message: '请输入岗位名称' }]}>
            <Input id="job-new-title" maxLength={200} />
          </Form.Item>
        </div>
        <Form.Item
          name="apply_url"
          label="岗位申请链接"
          rules={[
            { required: true, message: '请输入岗位申请链接' },
            { validator: httpUrlRule },
          ]}
        >
          <Input id="job-new-url" maxLength={2048} placeholder="https://careers.example.com/jobs/..." />
        </Form.Item>
        <div className="ag-form-grid">
          <Form.Item name="external_id" label="岗位 ID（可选）">
            <Input id="job-new-external" maxLength={120} />
          </Form.Item>
          <Form.Item name="batch_name" label="招聘批次（可选）">
            <Input id="job-new-batch" maxLength={120} placeholder="例如：2027 校招" />
          </Form.Item>
        </div>
        <Form.Item name="location" label="工作地点（可选）">
          <Input id="job-new-location" maxLength={120} placeholder="例如：深圳 / 上海" />
        </Form.Item>
      </Form>
      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ marginTop: 4 }} />
      ) : null}
    </Modal>
  );
}

export function CompaniesJobsPage() {
  const [activeTab, setActiveTab] = useState<'companies' | 'jobs'>('companies');

  // Companies filters & pagination
  const [q, setQ] = useState('');
  const [category, setCategory] = useState('');
  const [industry, setIndustry] = useState('');
  const [validity, setValidity] = useState('active');
  const [companyCursors, setCompanyCursors] = useState<Array<string | null>>([null]);
  const [createCompanyOpen, setCreateCompanyOpen] = useState(false);

  // Jobs filters & pagination
  const [jobCompanyFilter, setJobCompanyFilter] = useState<{ id: string; name: string } | null>(null);
  const [jobCursors, setJobCursors] = useState<Array<string | null>>([null]);
  const [importJobOpen, setImportJobOpen] = useState(false);

  useEffect(() => {
    setCompanyCursors([null]);
  }, [q, category, industry, validity]);

  useEffect(() => {
    setJobCursors([null]);
  }, [jobCompanyFilter]);

  const companyCursor = companyCursors[companyCursors.length - 1] ?? null;
  const companiesQuery = useCompaniesList({
    q: q.trim() || undefined,
    category: category.trim() || undefined,
    industry: industry.trim() || undefined,
    validity_status: validity || undefined,
    limit: 20,
    cursor: companyCursor,
  });

  const jobCursor = jobCursors[jobCursors.length - 1] ?? null;
  const jobsQuery = useJobsList({
    company_id: jobCompanyFilter?.id,
    limit: 20,
    cursor: jobCursor,
  });

  const companies = companiesQuery.data?.items ?? [];
  const jobs = jobsQuery.data?.items ?? [];

  const companyColumns: TableProps<Company>['columns'] = [
    {
      title: '企业',
      key: 'name',
      width: '22%',
      render: (_value, row) => (
        <div>
          <div className="ag-task-cell-title">{row.name}</div>
          <div className="ag-task-cell-sub">{row.group_name || '独立企业'}</div>
          <div className="ag-task-cell-id">{row.id}</div>
        </div>
      ),
    },
    {
      title: '类别 / 行业',
      key: 'category',
      width: 140,
      render: (_value, row) => (
        <div>
          <Tag bordered={false}>{row.category}</Tag>
          <div className="ag-task-cell-sub">{row.industry}</div>
        </div>
      ),
    },
    {
      title: '官方招聘入口',
      key: 'career_url',
      render: (_value, row) => (
        <span className="ag-mono" title={row.career_url}>
          {row.career_url}
        </span>
      ),
    },
    {
      title: 'ATS 提示',
      key: 'ats_hint',
      width: 100,
      render: (_value, row) => row.ats_hint || <span className="ag-muted">未知</span>,
    },
    {
      title: '来源',
      dataIndex: 'source',
      width: 96,
    },
    {
      title: '状态',
      key: 'status',
      width: 80,
      render: (_value, row) => (
        <Tag bordered={false} color={row.validity_status === 'active' ? 'success' : undefined}>
          {row.validity_status === 'active' ? '有效' : row.validity_status}
        </Tag>
      ),
    },
    {
      title: '最近验证',
      key: 'verified_at',
      width: 148,
      render: (_value, row) => formatDateTime(row.verified_at),
    },
    {
      title: '',
      key: 'action',
      width: 92,
      align: 'right',
      render: (_value, row) => (
        <Button
          type="link"
          size="small"
          style={{ paddingInline: 0 }}
          onClick={() => {
            setJobCompanyFilter({ id: row.id, name: row.name });
            setActiveTab('jobs');
          }}
        >
          查看岗位
        </Button>
      ),
    },
  ];

  const jobColumns: TableProps<Job>['columns'] = [
    {
      title: '企业 / 岗位',
      key: 'job',
      width: '26%',
      render: (_value, row) => (
        <div>
          <div className="ag-task-cell-title">{row.title}</div>
          <div className="ag-task-cell-sub">{row.company_name}</div>
          <div className="ag-task-cell-id">{row.id}</div>
        </div>
      ),
    },
    {
      title: '批次 / 地点',
      key: 'batch',
      width: 140,
      render: (_value, row) => (
        <div>
          <div style={{ fontSize: 12 }}>{row.batch_name || '—'}</div>
          <div className="ag-task-cell-sub">{row.location || '—'}</div>
        </div>
      ),
    },
    {
      title: '申请链接',
      key: 'apply_url',
      render: (_value, row) => (
        <span className="ag-mono" title={row.apply_url}>
          {row.apply_url}
        </span>
      ),
    },
    {
      title: '外部 ID',
      key: 'external_id',
      width: 110,
      render: (_value, row) =>
        row.external_id ? <span className="ag-mono">{row.external_id}</span> : <span className="ag-muted">—</span>,
    },
    {
      title: '采集时间',
      key: 'observed_at',
      width: 150,
      render: (_value, row) => formatDateTime(row.observed_at),
    },
  ];

  const companiesHasNext = Boolean(companiesQuery.data?.next_cursor);
  const jobsHasNext = Boolean(jobsQuery.data?.next_cursor);

  const companiesPanel = (
    <div className="ag-panel ag-table-card">
      <div className="ag-table-toolbar" style={{ flexWrap: 'wrap' }}>
        <Input
          allowClear
          value={q}
          onChange={(event) => setQ(event.target.value)}
          placeholder="搜索企业名称 / 集团"
          style={{ width: 200 }}
        />
        <Input
          allowClear
          value={category}
          onChange={(event) => setCategory(event.target.value)}
          placeholder="企业类别"
          style={{ width: 130 }}
        />
        <Input
          allowClear
          value={industry}
          onChange={(event) => setIndustry(event.target.value)}
          placeholder="行业"
          style={{ width: 130 }}
        />
        <Select
          value={validity}
          onChange={setValidity}
          style={{ width: 120 }}
          options={[
            { value: 'active', label: '有效入口' },
            { value: '', label: '全部状态' },
          ]}
        />
        <Button
          style={{ marginLeft: 'auto' }}
          type="primary"
          icon={<PlusOutlined />}
          onClick={() => setCreateCompanyOpen(true)}
        >
          新增企业
        </Button>
      </div>

      {companiesQuery.isLoading && !companiesQuery.data ? (
        <div style={{ padding: 16 }}>
          <Skeleton active paragraph={{ rows: 5 }} />
        </div>
      ) : companiesQuery.error && !companiesQuery.data ? (
        <div style={{ padding: 16 }}>
          <Alert
            type="error"
            showIcon
            message="无法加载企业目录"
            description={describeApiError(companiesQuery.error)}
          />
        </div>
      ) : (
        <Table<Company>
          rowKey="id"
          size="small"
          pagination={false}
          loading={companiesQuery.isFetching}
          columns={companyColumns}
          dataSource={companies}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="没有符合条件的企业，可点击「新增企业」手动维护官网入口。"
              />
            ),
          }}
        />
      )}

      <div className="ag-table-footer">
        <span>
          第 {companyCursors.length} 页 · 每页最多 20 条
          {companiesQuery.data?.next_cursor === null ? ' · 已到末页' : ''}
        </span>
        <span className="ag-table-footer-spacer" />
        <Button
          size="small"
          disabled={companyCursors.length <= 1}
          onClick={() =>
            setCompanyCursors((prev) => (prev.length > 1 ? prev.slice(0, -1) : prev))
          }
        >
          上一页
        </Button>
        <Button
          size="small"
          disabled={!companiesHasNext}
          onClick={() => {
            const next = companiesQuery.data?.next_cursor;
            if (next) setCompanyCursors((prev) => [...prev, next]);
          }}
        >
          下一页
        </Button>
      </div>
    </div>
  );

  const jobsPanel = (
    <div className="ag-panel ag-table-card">
      <div className="ag-table-toolbar" style={{ flexWrap: 'wrap' }}>
        {jobCompanyFilter ? (
          <Tag
            closable
            onClose={() => setJobCompanyFilter(null)}
            bordered={false}
            color="geekblue"
          >
            仅显示：{jobCompanyFilter.name}
          </Tag>
        ) : (
          <span className="ag-muted" style={{ fontSize: 12 }}>
            全部已导入岗位（投递任务创建时会自动导入对应岗位）
          </span>
        )}
        <Button
          style={{ marginLeft: 'auto' }}
          type="primary"
          icon={<PlusOutlined />}
          onClick={() => setImportJobOpen(true)}
        >
          导入岗位
        </Button>
      </div>

      {jobsQuery.isLoading && !jobsQuery.data ? (
        <div style={{ padding: 16 }}>
          <Skeleton active paragraph={{ rows: 5 }} />
        </div>
      ) : jobsQuery.error && !jobsQuery.data ? (
        <div style={{ padding: 16 }}>
          <Alert
            type="error"
            showIcon
            message="无法加载岗位列表"
            description={describeApiError(jobsQuery.error)}
          />
        </div>
      ) : (
        <Table<Job>
          rowKey="id"
          size="small"
          pagination={false}
          loading={jobsQuery.isFetching}
          columns={jobColumns}
          dataSource={jobs}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={
                  jobCompanyFilter
                    ? '该企业暂无已导入岗位'
                    : '暂无岗位。创建投递任务或点击「导入岗位」后会出现在这里。'
                }
              />
            ),
          }}
        />
      )}

      <div className="ag-table-footer">
        <span>
          第 {jobCursors.length} 页 · 每页最多 20 条
          {jobsQuery.data?.next_cursor === null ? ' · 已到末页' : ''}
        </span>
        <span className="ag-table-footer-spacer" />
        <Button
          size="small"
          disabled={jobCursors.length <= 1}
          onClick={() => setJobCursors((prev) => (prev.length > 1 ? prev.slice(0, -1) : prev))}
        >
          上一页
        </Button>
        <Button
          size="small"
          disabled={!jobsHasNext}
          onClick={() => {
            const next = jobsQuery.data?.next_cursor;
            if (next) setJobCursors((prev) => [...prev, next]);
          }}
        >
          下一页
        </Button>
      </div>
    </div>
  );

  return (
    <>
      <PageHeader
        title="企业岗位"
        subtitle="维护企业官网目录与已导入岗位；企业目录与执行引擎解耦，手动岗位链接无需依赖目录。"
        actions={
          <Button
            icon={<ReloadOutlined />}
            onClick={() => {
              if (activeTab === 'companies') void companiesQuery.refetch();
              else void jobsQuery.refetch();
            }}
            loading={
              activeTab === 'companies'
                ? companiesQuery.isFetching && !companiesQuery.isLoading
                : jobsQuery.isFetching && !jobsQuery.isLoading
            }
          >
            刷新
          </Button>
        }
      />

      <Tabs
        activeKey={activeTab}
        onChange={(key) => setActiveTab(key as 'companies' | 'jobs')}
        items={[
          { key: 'companies', label: '企业目录', children: companiesPanel },
          { key: 'jobs', label: '岗位列表', children: jobsPanel },
        ]}
      />

      {createCompanyOpen ? <CreateCompanyModal onClose={() => setCreateCompanyOpen(false)} /> : null}
      {importJobOpen ? <ImportJobModal onClose={() => setImportJobOpen(false)} /> : null}
    </>
  );
}
