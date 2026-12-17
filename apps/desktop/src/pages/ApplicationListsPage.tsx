import { useEffect, useMemo, useState } from 'react';
import { Alert, App, Button, Empty, Skeleton, Space, Table, Tag, Tooltip } from 'antd';
import type { TableProps } from 'antd';
import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  PlusOutlined,
  ReloadOutlined,
} from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type {
  ApiResult,
  ApplicationListDetail,
  ApplicationListItem,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { CreateApplicationListModal } from '../components/CreateApplicationListModal';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import {
  invalidateApplicationListQueries,
  queryKeys,
  useApplicationList,
  useApplicationLists,
  useResumes,
} from '../api/hooks';
import { navigate } from '../state/route';
import { useFocusTask } from '../state/focusTask';
import {
  APPLICATION_ITEM_STATE_META,
  APPLICATION_LIST_STATUS_META,
  canRetryListItem,
  canSkipListItem,
  itemBlockReason,
  itemHeadline,
  moveItemIds,
  sortListItems,
} from '../utils/applicationLists';
import { formatDateTime, formatRelative, shortId } from '../utils/format';

function ListItemStateTag({ state }: { state: ApplicationListItem['state'] }) {
  const meta = APPLICATION_ITEM_STATE_META[state];
  return (
    <Tag
      bordered={false}
      color={meta?.color}
      style={{ marginInlineEnd: 0, fontWeight: 500, lineHeight: '20px' }}
    >
      {meta?.label ?? state}
    </Tag>
  );
}

export function ApplicationListsPage() {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const { setFocusTaskId } = useFocusTask();
  const listsQuery = useApplicationLists();
  const resumesQuery = useResumes();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const summaries = useMemo(() => listsQuery.data?.items ?? [], [listsQuery.data]);
  const detailQuery = useApplicationList(selectedId);
  const list = detailQuery.data;
  const items = useMemo(() => sortListItems(list?.items ?? []), [list?.items]);

  const resumeNames = useMemo(() => {
    const map = new Map<string, string>();
    for (const resume of resumesQuery.data?.items ?? []) {
      map.set(resume.resume_id, resume.display_name);
    }
    return map;
  }, [resumesQuery.data]);

  useEffect(() => {
    if (summaries.length === 0) return;
    if (selectedId === null) setSelectedId(summaries[0].list_id);
  }, [summaries, selectedId]);

  const applyUpdatedDetail = (detail: ApplicationListDetail) => {
    qc.setQueryData(queryKeys.applicationList(detail.list_id), detail);
    invalidateApplicationListQueries(qc);
    void qc.invalidateQueries({ queryKey: ['tasks'] });
  };

  const runAction = async (
    key: string,
    action: () => Promise<ApiResult<ApplicationListDetail>>,
    successText: string,
  ) => {
    if (busyKey !== null || !list) return;
    setBusyKey(key);
    setActionError(null);
    try {
      const res = await action();
      if (!res.ok) {
        const err = new ApiClientError(res.status, res.error);
        if (res.error.code === 'VERSION_CONFLICT' || res.error.code === 'STATE_CONFLICT') {
          message.warning(describeApiError(err));
          invalidateApplicationListQueries(qc);
        } else {
          setActionError(describeApiError(err));
        }
        return;
      }
      applyUpdatedDetail(res.data);
      message.success(successText);
    } catch (exc) {
      setActionError(describeApiError(exc));
    } finally {
      setBusyKey(null);
    }
  };

  const startList = () => {
    if (!list) return;
    void runAction(
      'start',
      () =>
        getBridge().startApplicationList(list.list_id, { expected_revision: list.revision }),
      list.status === 'draft' ? '已开始投递' : '已继续投递',
    );
  };

  const pauseList = () => {
    if (!list) return;
    void runAction(
      'pause',
      () =>
        getBridge().pauseApplicationList(list.list_id, { expected_revision: list.revision }),
      '已暂停清单',
    );
  };

  const skipItem = (item: ApplicationListItem) => {
    if (!list) return;
    void runAction(
      `skip:${item.item_id}`,
      () =>
        getBridge().skipApplicationListItem(list.list_id, item.item_id, {
          expected_revision: list.revision,
        }),
      '已跳过该条投递',
    );
  };

  const retryItem = (item: ApplicationListItem) => {
    if (!list) return;
    void runAction(
      `retry:${item.item_id}`,
      () =>
        getBridge().retryApplicationListItem(list.list_id, item.item_id, {
          expected_revision: list.revision,
        }),
      '已重新加入投递',
    );
  };

  const moveItem = (index: number, direction: -1 | 1) => {
    if (!list) return;
    const nextIds = moveItemIds(items, index, direction);
    if (!nextIds) return;
    const movedId = items[index]?.item_id ?? '';
    void runAction(
      `move:${direction}:${movedId}`,
      () =>
        getBridge().reorderApplicationListItems(list.list_id, {
          expected_revision: list.revision,
          item_ids: nextIds,
        }),
      direction === -1 ? '已上移' : '已下移',
    );
  };

  const openTask = (taskId: string) => {
    setFocusTaskId(taskId);
    navigate(`tasks/${taskId}`);
  };

  const refreshAll = () => {
    void listsQuery.refetch();
    if (selectedId) void detailQuery.refetch();
  };

  const actionDisabled = busyKey !== null;
  const reorderLocked = list?.status === 'running';
  const invalidItems = items.filter((item) => item.state === 'invalid');

  const columns: TableProps<ApplicationListItem>['columns'] = [
    {
      title: '序号',
      key: 'order',
      width: 56,
      align: 'center',
      render: (_value, _item, index) => <span className="ag-mono">{index + 1}</span>,
    },
    {
      title: '企业 / 岗位',
      key: 'job',
      render: (_value, item) => {
        const headline = itemHeadline(item);
        return (
          <div>
            <div className="ag-task-cell-title">{headline.title}</div>
            <div className="ag-task-cell-sub">{headline.company}</div>
          </div>
        );
      },
    },
    {
      title: '状态',
      key: 'state',
      width: 110,
      render: (_value, item) => <ListItemStateTag state={item.state} />,
    },
    {
      title: '当前卡点',
      key: 'blocked',
      width: 180,
      render: (_value, item) => {
        const reason = itemBlockReason(item);
        return reason ? reason : <span className="ag-muted">—</span>;
      },
    },
    {
      title: '简历版本',
      key: 'resume',
      width: 130,
      render: (_value, item) =>
        item.resume_version_id ? (
          <span title={item.resume_version_id}>
            {resumeNames.get(item.resume_version_id) ?? shortId(item.resume_version_id, 10)}
          </span>
        ) : (
          <span className="ag-muted">默认资料</span>
        ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 250,
      align: 'right',
      render: (_value, item, index) => {
        const canSkip = canSkipListItem(item.state);
        const canRetry = canRetryListItem(item.state);
        const upDisabled = reorderLocked || actionDisabled || index === 0;
        const downDisabled = reorderLocked || actionDisabled || index === items.length - 1;
        const reorderTip = reorderLocked ? '暂停后可调整顺序' : null;
        return (
          <Space size={2} wrap style={{ justifyContent: 'flex-end' }}>
            {item.task_id ? (
              <Button
                type="link"
                size="small"
                style={{ paddingInline: 4 }}
                onClick={() => openTask(item.task_id as string)}
              >
                查看任务
              </Button>
            ) : null}
            <Button
              type="link"
              size="small"
              style={{ paddingInline: 4 }}
              loading={busyKey === `skip:${item.item_id}`}
              disabled={!canSkip || actionDisabled}
              onClick={() => skipItem(item)}
            >
              跳过
            </Button>
            <Button
              type="link"
              size="small"
              style={{ paddingInline: 4 }}
              loading={busyKey === `retry:${item.item_id}`}
              disabled={!canRetry || actionDisabled}
              onClick={() => retryItem(item)}
            >
              重试
            </Button>
            <Tooltip title={reorderTip ?? '上移'}>
              <span>
                <Button
                  size="small"
                  type="text"
                  icon={<ArrowUpOutlined />}
                  aria-label="上移"
                  loading={busyKey === `move:-1:${item.item_id}`}
                  disabled={upDisabled}
                  onClick={() => moveItem(index, -1)}
                />
              </span>
            </Tooltip>
            <Tooltip title={reorderTip ?? '下移'}>
              <span>
                <Button
                  size="small"
                  type="text"
                  icon={<ArrowDownOutlined />}
                  aria-label="下移"
                  loading={busyKey === `move:1:${item.item_id}`}
                  disabled={downDisabled}
                  onClick={() => moveItem(index, 1)}
                />
              </span>
            </Tooltip>
          </Space>
        );
      },
    },
  ];

  const listsPanel = (
    <div className="ag-panel ag-review-list">
      <div className="ag-panel-head">
        <h2 className="ag-panel-title">我的清单</h2>
        <span className="ag-panel-meta">{summaries.length} 个</span>
      </div>
      <div className="ag-panel-body flush">
        {listsQuery.isLoading && !listsQuery.data ? (
          <div style={{ padding: 14 }}>
            <Skeleton active paragraph={{ rows: 4 }} />
          </div>
        ) : listsQuery.error && !listsQuery.data ? (
          <div style={{ padding: 14 }}>
            <Alert
              type="error"
              showIcon
              message="无法加载投递清单"
              description={describeApiError(listsQuery.error)}
            />
          </div>
        ) : (
          <div className="ag-list">
            {summaries.map((summary) => {
              const meta = APPLICATION_LIST_STATUS_META[summary.status];
              const selected = summary.list_id === selectedId;
              return (
                <button
                  key={summary.list_id}
                  type="button"
                  className={`ag-list-row${selected ? ' selected' : ''}`}
                  onClick={() => {
                    setSelectedId(summary.list_id);
                    setActionError(null);
                  }}
                >
                  <div className="ag-list-main">
                    <div className="ag-list-title">{summary.name}</div>
                    <div className="ag-list-sub">
                      共 {summary.total_count} 条 · 进行中 {summary.active_count} · 等待你{' '}
                      {summary.waiting_count}
                    </div>
                    <div className="ag-list-sub">
                      成功 {summary.succeeded_count} · 失败 {summary.failed_count} ·{' '}
                      {formatRelative(summary.updated_at)}
                    </div>
                  </div>
                  <Tag
                    bordered={false}
                    color={meta?.color}
                    style={{ marginInlineEnd: 0, flex: 'none', fontWeight: 500 }}
                  >
                    {meta?.label ?? summary.status}
                  </Tag>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );

  const detailPanel =
    list ? (
      <>
        {actionError ? (
          <Alert
            type="error"
            showIcon
            closable
            onClose={() => setActionError(null)}
            message={actionError}
          />
        ) : null}

        <div className="ag-panel">
          <div className="ag-panel-body">
            <div className="ag-selected-task-bar">
              <div className="ag-selected-task-main">
                <div className="ag-selected-task-title">{list.name}</div>
                <div className="ag-selected-task-sub">
                  共 {list.total_count} 条 · 进行中 {list.active_count} · 等待你{' '}
                  {list.waiting_count} · 成功 {list.succeeded_count} · 失败 {list.failed_count} ·
                  更新于 {formatDateTime(list.updated_at)}
                </div>
              </div>
              <Tag
                bordered={false}
                color={APPLICATION_LIST_STATUS_META[list.status]?.color}
                style={{ marginInlineEnd: 0, fontWeight: 500 }}
              >
                {APPLICATION_LIST_STATUS_META[list.status]?.label ?? list.status}
              </Tag>
              {list.status === 'running' ? (
                <Button
                  onClick={pauseList}
                  loading={busyKey === 'pause'}
                  disabled={actionDisabled}
                >
                  暂停清单
                </Button>
              ) : null}
              {list.status === 'draft' || list.status === 'paused' ? (
                <Button
                  type="primary"
                  onClick={startList}
                  loading={busyKey === 'start'}
                  disabled={actionDisabled}
                >
                  {list.status === 'draft' ? '开始投递' : '继续投递'}
                </Button>
              ) : null}
            </div>
          </div>
        </div>

        <div className="ag-panel ag-table-card">
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">投递条目</h2>
            <span className="ag-panel-meta">
              {reorderLocked
                ? '清单正在运行，暂停后可调整顺序'
                : `共 ${items.length} 条 · 可按顺序调整`}
            </span>
          </div>

          {invalidItems.length > 0 ? (
            <div style={{ padding: '12px 14px 0' }}>
              <Alert
                type="warning"
                showIcon
                message={`有 ${invalidItems.length} 条链接无法创建投递任务`}
                description={
                  <div>
                    {invalidItems.map((item) => (
                      <div key={item.item_id}>
                        <span className="ag-mono">{item.apply_url}</span>：
                        {itemBlockReason(item) ?? '该链接无法创建投递任务'}
                      </div>
                    ))}
                  </div>
                }
              />
            </div>
          ) : null}

          <Table<ApplicationListItem>
            rowKey="item_id"
            size="small"
            pagination={false}
            columns={columns}
            dataSource={items}
            scroll={{ x: 860 }}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description="清单中还没有条目。"
                />
              ),
            }}
          />
        </div>
      </>
    ) : null;

  const hasSummaries = summaries.length > 0;

  return (
    <>
      <PageHeader
        title="投递清单"
        subtitle="一次加入多家公司，按顺序自动推进；需要验证码或补充信息时会停下来等你处理。"
        actions={
          <>
            <Button
              icon={<ReloadOutlined />}
              onClick={refreshAll}
              loading={listsQuery.isFetching && !listsQuery.isLoading}
            >
              刷新
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              新建投递清单
            </Button>
          </>
        }
      />

      {listsQuery.isLoading && !listsQuery.data ? (
        <div className="ag-panel">
          <div className="ag-panel-body">
            <Skeleton active paragraph={{ rows: 5 }} />
          </div>
        </div>
      ) : listsQuery.error && !listsQuery.data ? (
        <div className="ag-panel">
          <div className="ag-panel-body">
            <Alert
              type="error"
              showIcon
              message="无法加载投递清单"
              description={describeApiError(listsQuery.error)}
            />
          </div>
        </div>
      ) : !hasSummaries ? (
        <div className="ag-panel">
          <div className="ag-panel-body">
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description="还没有投递清单。把多个岗位链接一次粘贴进来，就能按顺序自动推进投递。"
              style={{ padding: '36px 0' }}
            >
              <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
                新建投递清单
              </Button>
            </Empty>
          </div>
        </div>
      ) : (
        <div className="ag-review-grid">
          {listsPanel}
          <div className="ag-section-stack">
            {selectedId === null ? (
              <div className="ag-panel">
                <div className="ag-panel-body">
                  <div className="ag-empty-inline">请选择左侧清单查看投递进度。</div>
                </div>
              </div>
            ) : detailQuery.isLoading && !list ? (
              <div className="ag-panel">
                <div className="ag-panel-body">
                  <Skeleton active paragraph={{ rows: 5 }} />
                </div>
              </div>
            ) : detailQuery.error && !list ? (
              <div className="ag-panel">
                <div className="ag-panel-body">
                  <Alert
                    type="error"
                    showIcon
                    message="无法加载清单详情"
                    description={describeApiError(detailQuery.error)}
                  />
                </div>
              </div>
            ) : detailPanel ?? (
              <div className="ag-panel">
                <div className="ag-panel-body">
                  <div className="ag-empty-inline">清单不存在或已被移除，请刷新后重试。</div>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      <CreateApplicationListModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={(listId) => {
          setSelectedId(listId);
          setActionError(null);
          setCreateOpen(false);
        }}
      />
    </>
  );
}
