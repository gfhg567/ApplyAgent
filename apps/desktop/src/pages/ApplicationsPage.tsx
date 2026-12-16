import { useMemo, useState } from 'react';
import { Alert, Button, Empty, Select, Skeleton, Table, Tag } from 'antd';
import type { TableProps } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import type { ApplicationRecord } from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { describeApiError } from '../api/bridge';
import { jobHeadline, useApplicationsList, useJobsMap } from '../api/hooks';
import { navigate } from '../state/route';
import { APPLICATION_RESULT_LABELS, formatDateTime, shortId } from '../utils/format';

export function ApplicationsPage() {
  const jobsMap = useJobsMap();
  const [resultFilter, setResultFilter] = useState('');
  const [cursors, setCursors] = useState<Array<string | null>>([null]);
  const cursor = cursors[cursors.length - 1] ?? null;
  const applicationsQuery = useApplicationsList({ limit: 20, cursor });

  const items = applicationsQuery.data?.items ?? [];
  const filtered = useMemo(() => {
    if (!resultFilter) return items;
    return items.filter((item) => item.result === resultFilter);
  }, [items, resultFilter]);

  const columns: TableProps<ApplicationRecord>['columns'] = [
    {
      title: '企业 / 岗位',
      key: 'job',
      width: '28%',
      render: (_value, row) => {
        const headline = jobHeadline(jobsMap.get(row.job_ref), row.job_ref);
        return (
          <div>
            <div className="ag-task-cell-title">{headline.title}</div>
            <div className="ag-task-cell-sub">{headline.company}</div>
            <div className="ag-task-cell-id">{row.job_ref}</div>
          </div>
        );
      },
    },
    {
      title: '结果',
      key: 'result',
      width: 110,
      render: (_value, row) => (
        <Tag
          bordered={false}
          color={
            row.result === 'verified_success'
              ? 'success'
              : row.result === 'unknown'
                ? 'warning'
                : undefined
          }
          style={{ marginInlineEnd: 0 }}
        >
          {APPLICATION_RESULT_LABELS[row.result] ?? row.result}
        </Tag>
      ),
    },
    {
      title: '申请标识',
      dataIndex: 'application_key',
      width: 150,
      render: (value: string) => <span className="ag-mono">{value}</span>,
    },
    {
      title: '回执编号',
      key: 'receipt_id',
      width: 170,
      render: (_value, row) =>
        row.receipt_id ? (
          <span className="ag-mono">{row.receipt_id}</span>
        ) : (
          <span className="ag-muted">—</span>
        ),
    },
    {
      title: '投递时间',
      dataIndex: 'submitted_at',
      width: 165,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '任务',
      key: 'task',
      width: 120,
      align: 'right',
      render: (_value, row) => (
        <Button
          type="link"
          size="small"
          style={{ paddingInline: 0 }}
          onClick={(event) => {
            event.stopPropagation();
            navigate(`tasks/${row.task_id}`);
          }}
        >
          {shortId(row.task_id, 10)}
        </Button>
      ),
    },
  ];

  const hasNext = Boolean(applicationsQuery.data?.next_cursor);

  return (
    <>
      <PageHeader
        title="投递记录"
        subtitle="保存企业、岗位、申请时间、结果与脱敏凭证；区分系统核验成功、待核验与失败，历史记录用于重复投递检查。"
        actions={
          <Button
            icon={<ReloadOutlined />}
            onClick={() => void applicationsQuery.refetch()}
            loading={applicationsQuery.isFetching && !applicationsQuery.isLoading}
          >
            刷新
          </Button>
        }
      />

      <div className="ag-panel ag-table-card">
        <div className="ag-table-toolbar">
          <Select
            value={resultFilter}
            onChange={(value) => setResultFilter(value)}
            style={{ width: 160 }}
            options={[
              { value: '', label: '全部结果' },
              { value: 'verified_success', label: '已核验成功' },
              { value: 'unknown', label: '待核验' },
              { value: 'failed', label: '未成功' },
            ]}
          />
          <span className="ag-muted" style={{ marginLeft: 'auto', fontSize: 11.5 }}>
            本页 {filtered.length} / {items.length} 条 · 点击行首箭头查看脱敏凭证
          </span>
        </div>

        {applicationsQuery.isLoading && !applicationsQuery.data ? (
          <div style={{ padding: 16 }}>
            <Skeleton active paragraph={{ rows: 5 }} />
          </div>
        ) : applicationsQuery.error && !applicationsQuery.data ? (
          <div style={{ padding: 16 }}>
            <Alert
              type="error"
              showIcon
              message="无法加载投递记录"
              description={describeApiError(applicationsQuery.error)}
            />
          </div>
        ) : (
          <Table<ApplicationRecord>
            rowKey="id"
            size="small"
            pagination={false}
            loading={applicationsQuery.isFetching}
            columns={columns}
            dataSource={filtered}
            expandable={{
              expandedRowRender: (record) => (
                <div>
                  <div className="ag-manifest-section-title" style={{ marginTop: 0 }}>
                    脱敏凭证（evidence）
                  </div>
                  <pre className="ag-pre">{JSON.stringify(record.evidence ?? {}, null, 2)}</pre>
                </div>
              ),
            }}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description={
                    items.length === 0
                      ? '暂无投递记录，完成审核授权与提交核验后会出现在这里。'
                      : '没有符合结果筛选的记录'
                  }
                >
                  {items.length === 0 ? (
                    <Button type="primary" onClick={() => navigate('tasks')}>
                      前往投递任务中心
                    </Button>
                  ) : null}
                </Empty>
              ),
            }}
          />
        )}

        <div className="ag-table-footer">
          <span>
            第 {cursors.length} 页 · 每页最多 20 条
            {applicationsQuery.data?.next_cursor === null ? ' · 已到末页' : ''}
          </span>
          <span className="ag-table-footer-spacer" />
          <Button
            size="small"
            disabled={cursors.length <= 1}
            onClick={() => setCursors((prev) => (prev.length > 1 ? prev.slice(0, -1) : prev))}
          >
            上一页
          </Button>
          <Button
            size="small"
            disabled={!hasNext}
            onClick={() => {
              const next = applicationsQuery.data?.next_cursor;
              if (next) setCursors((prev) => [...prev, next]);
            }}
          >
            下一页
          </Button>
        </div>
      </div>
    </>
  );
}
