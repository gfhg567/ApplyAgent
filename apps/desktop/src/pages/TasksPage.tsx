import { useEffect, useMemo, useState } from 'react';
import { Button, Empty, Input, Select, Table, Tag } from 'antd';
import type { TableProps } from 'antd';
import { PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import type { TaskSummary } from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { StateTag } from '../components/StateTag';
import { CreateTaskModal } from '../components/CreateTaskModal';
import { jobHeadline, useJobsMap, useTasksList } from '../api/hooks';
import { navigate } from '../state/route';
import { useFocusTask } from '../state/focusTask';
import {
  FORM_TYPE_LABELS,
  formatDateTime,
  formatRelative,
  TASK_STATE_META,
  TASK_STATE_ORDER,
} from '../utils/format';

export function TasksPage() {
  const [createOpen, setCreateOpen] = useState(false);
  const [stateFilter, setStateFilter] = useState('');
  const [search, setSearch] = useState('');
  const [cursors, setCursors] = useState<Array<string | null>>([null]);
  const { setFocusTaskId } = useFocusTask();
  const jobsMap = useJobsMap();

  const cursor = cursors[cursors.length - 1] ?? null;
  const tasksQuery = useTasksList(stateFilter, cursor);

  useEffect(() => {
    setCursors([null]);
  }, [stateFilter]);

  const items = tasksQuery.data?.items ?? [];

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return items;
    return items.filter((task) => {
      const job = jobsMap.get(task.job_ref);
      const haystack = `${task.task_id} ${task.job_ref} ${job?.company_name ?? ''} ${
        job?.title ?? ''
      }`.toLowerCase();
      return haystack.includes(needle);
    });
  }, [items, jobsMap, search]);

  const openTask = (taskId: string) => {
    setFocusTaskId(taskId);
    navigate(`tasks/${taskId}`);
  };

  const columns: TableProps<TaskSummary>['columns'] = [
    {
      title: '企业 / 岗位',
      key: 'job',
      width: '32%',
      render: (_value, task) => {
        const headline = jobHeadline(jobsMap.get(task.job_ref), task.job_ref);
        return (
          <div>
            <div className="ag-task-cell-title">{headline.title}</div>
            <div className="ag-task-cell-sub">{headline.company}</div>
            <div className="ag-task-cell-id">{task.task_id}</div>
          </div>
        );
      },
    },
    {
      title: '表单形态',
      key: 'form_type',
      width: 110,
      render: (_value, task) => (
        <Tag bordered={false}>{FORM_TYPE_LABELS[task.form_type] ?? task.form_type}</Tag>
      ),
    },
    {
      title: '状态',
      key: 'state',
      width: 140,
      render: (_value, task) => (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 3, alignItems: 'flex-start' }}>
          <StateTag state={task.state} />
          {task.control_request ? (
            <span className="ag-muted" style={{ fontSize: 11 }}>
              {task.control_request === 'pause' ? '等待暂停' : '等待取消'}
            </span>
          ) : task.waiting_for_slot ? (
            <span className="ag-muted" style={{ fontSize: 11 }}>
              排队等待执行名额
            </span>
          ) : null}
        </div>
      ),
    },
    {
      title: '版本',
      key: 'revision',
      width: 72,
      align: 'right',
      render: (_value, task) => <span className="ag-mono">v{task.revision}</span>,
    },
    {
      title: '最近事件',
      key: 'last_event_id',
      width: 88,
      align: 'right',
      render: (_value, task) => <span className="ag-mono">#{task.last_event_id}</span>,
    },
    {
      title: '最近更新',
      key: 'updated_at',
      width: 120,
      render: (_value, task) => (
        <span title={formatDateTime(task.updated_at)} style={{ color: 'var(--ag-text-2)' }}>
          {formatRelative(task.updated_at)}
        </span>
      ),
    },
    {
      title: '',
      key: 'action',
      width: 72,
      align: 'right',
      render: (_value, task) => (
        <Button
          type="link"
          size="small"
          style={{ paddingInline: 0 }}
          onClick={(event) => {
            event.stopPropagation();
            openTask(task.task_id);
          }}
        >
          查看
        </Button>
      ),
    },
  ];

  const hasNext = Boolean(tasksQuery.data?.next_cursor);
  const hasPrev = cursors.length > 1;
  const pageIndex = cursors.length;

  return (
    <>
      <PageHeader
        title="投递任务中心"
        subtitle="创建投递任务，实时查看执行进度，并在关键节点进行人工控制。"
        actions={
          <>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => void tasksQuery.refetch()}
              loading={tasksQuery.isFetching && !tasksQuery.isLoading}
            >
              刷新
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              新建投递任务
            </Button>
          </>
        }
      />

      <div className="ag-panel ag-table-card">
        <div className="ag-table-toolbar">
          <Select
            value={stateFilter}
            onChange={(value) => {
              setStateFilter(value);
              setSearch('');
            }}
            style={{ width: 168 }}
            options={[
              { value: '', label: '全部状态' },
              ...TASK_STATE_ORDER.map((state) => ({
                value: state,
                label: TASK_STATE_META[state].label,
              })),
            ]}
          />
          <Input
            allowClear
            prefix={<SearchOutlined style={{ color: 'var(--ag-text-3)' }} />}
            placeholder="筛选当前页：企业 / 岗位 / 任务 ID"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            style={{ width: 280 }}
          />
          <span className="ag-muted" style={{ marginLeft: 'auto', fontSize: 11.5 }}>
            {search.trim() ? `本页匹配 ${filtered.length} / ${items.length} 条` : `本页 ${items.length} 条`}
          </span>
        </div>

        <Table<TaskSummary>
          rowKey="task_id"
          size="small"
          columns={columns}
          dataSource={filtered}
          loading={tasksQuery.isFetching}
          pagination={false}
          onRow={(task) => ({
            onClick: () => openTask(task.task_id),
            style: { cursor: 'pointer' },
          })}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={
                  stateFilter || search.trim()
                    ? '没有符合条件的任务'
                    : '还没有投递任务，点击右上角「新建投递任务」开始。'
                }
              />
            ),
          }}
        />

        <div className="ag-table-footer">
          <span>
            第 {pageIndex} 页 · 每页最多 20 条
            {tasksQuery.data?.next_cursor === null ? ' · 已到末页' : ''}
          </span>
          <span className="ag-table-footer-spacer" />
          <Button
            size="small"
            disabled={!hasPrev}
            onClick={() => setCursors((prev) => (prev.length > 1 ? prev.slice(0, -1) : prev))}
          >
            上一页
          </Button>
          <Button
            size="small"
            disabled={!hasNext}
            onClick={() => {
              const next = tasksQuery.data?.next_cursor;
              if (next) setCursors((prev) => [...prev, next]);
            }}
          >
            下一页
          </Button>
        </div>
      </div>

      <CreateTaskModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={(taskId) => openTask(taskId)}
      />
    </>
  );
}
