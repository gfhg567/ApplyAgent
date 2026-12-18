import { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  App,
  Button,
  Checkbox,
  Empty,
  Input,
  Select,
  Skeleton,
  Space,
  Tabs,
  Tag,
  Tooltip,
} from 'antd';
import {
  ExportOutlined,
  OrderedListOutlined,
  ReloadOutlined,
  SearchOutlined,
  SendOutlined,
} from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type {
  DiscoveryJobCard,
  DiscoverySearchResult,
  DiscoverySource,
  DiscoverySourceGroup,
  DiscoverySourceStatus,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { AddToApplicationListModal } from '../components/AddToApplicationListModal';
import { CreateTaskModal } from '../components/CreateTaskModal';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { useDiscoveredJobs, useDiscoverySources } from '../api/hooks';
import { useFocusTask } from '../state/focusTask';
import { navigate } from '../state/route';
import { formatDateTime } from '../utils/format';

const GROUP_ORDER: DiscoverySourceGroup[] = ['public', 'login', 'ats'];

const GROUP_LABELS: Record<DiscoverySourceGroup, string> = {
  public: '免登录公开来源',
  login: '需登录来源（可见浏览器人工登录）',
  ats: 'ATS 平台与企业官网',
};

const STATUS_META: Record<DiscoverySourceStatus, { label: string; color?: string }> = {
  ok: { label: '成功', color: 'success' },
  empty: { label: '无结果', color: 'default' },
  login_required: { label: '需登录', color: 'warning' },
  captcha_required: { label: '需验证', color: 'warning' },
  manual: { label: '需官网', color: 'default' },
  error: { label: '失败', color: 'error' },
  skipped: { label: '跳过', color: 'default' },
};

export function JobDiscoveryPage() {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const { setFocusTaskId } = useFocusTask();
  const sourcesQuery = useDiscoverySources();
  const savedQuery = useDiscoveredJobs(200);

  const [keyword, setKeyword] = useState('');
  const [city, setCity] = useState('');
  const [limit, setLimit] = useState(100);
  const [selectedIds, setSelectedIds] = useState<string[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [result, setResult] = useState<DiscoverySearchResult | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<'results' | 'saved'>('results');
  const [selectedUrls, setSelectedUrls] = useState<string[]>([]);
  const [listTarget, setListTarget] = useState<DiscoveryJobCard[] | null>(null);
  const [taskTarget, setTaskTarget] = useState<DiscoveryJobCard | null>(null);

  const sources = useMemo(() => sourcesQuery.data?.items ?? [], [sourcesQuery.data]);
  const savedItems = useMemo(() => savedQuery.data?.items ?? [], [savedQuery.data]);
  const cardsByUrl = useMemo(() => {
    const map = new Map<string, DiscoveryJobCard>();
    for (const card of savedItems) map.set(card.apply_url, card);
    for (const card of result?.items ?? []) map.set(card.apply_url, card);
    return map;
  }, [savedItems, result]);
  const selectedCards = useMemo(
    () =>
      selectedUrls
        .map((url) => cardsByUrl.get(url))
        .filter((card): card is DiscoveryJobCard => Boolean(card)),
    [selectedUrls, cardsByUrl],
  );

  const toggleSelected = (url: string, checked: boolean) => {
    setSelectedUrls((prev) => {
      if (checked) return prev.includes(url) ? prev : [...prev, url];
      return prev.filter((item) => item !== url);
    });
  };

  // Default channels come from backend metadata (public HTTP channels; mock-only in demo mode).
  useEffect(() => {
    if (selectedIds !== null || sources.length === 0) return;
    setSelectedIds(
      sources.filter((s) => s.default_selected && s.searchable).map((s) => s.id),
    );
  }, [sources, selectedIds]);

  const groupedSources = useMemo(() => {
    const groups: Array<{ key: DiscoverySourceGroup; label: string; items: DiscoverySource[] }> = [];
    for (const key of GROUP_ORDER) {
      const items = sources.filter((s) => s.group === key);
      if (items.length > 0) groups.push({ key, label: GROUP_LABELS[key] ?? key, items });
    }
    return groups;
  }, [sources]);

  const toggleSource = (id: string, checked: boolean) => {
    setSelectedIds((prev) => {
      const base = prev ?? [];
      if (checked) return base.includes(id) ? base : [...base, id];
      return base.filter((item) => item !== id);
    });
  };

  const runSearch = async () => {
    const kw = keyword.trim();
    const ct = city.trim();
    if (!kw && !ct) {
      message.warning('请输入岗位关键词或城市');
      return;
    }
    if (searching) return;
    setSearching(true);
    setErrorText(null);
    setSelectedUrls([]);
    try {
      const chosen = selectedIds && selectedIds.length > 0 ? selectedIds : undefined;
      const res = await getBridge().searchDiscoveryJobs({
        keyword: kw,
        city: ct,
        source_ids: chosen,
        limit,
      });
      if (!res.ok) throw new ApiClientError(res.status, res.error);
      setResult(res.data);
      setActiveTab('results');
      void qc.invalidateQueries({ queryKey: ['discovery', 'jobs'] });
      void qc.invalidateQueries({ queryKey: ['jobs'] });
      if (res.data.total === 0) {
        message.info('本次检索没有获取到岗位，可查看渠道状态或打开官网自行搜索');
      }
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setSearching(false);
    }
  };

  const openLink = async (url: string) => {
    try {
      const res = await getBridge().openExternalLink(url);
      if (!res.ok) throw new ApiClientError(res.status, res.error);
    } catch (exc) {
      message.error(describeApiError(exc));
    }
  };

  const pendingLogin = useMemo(
    () =>
      (result?.sources ?? []).filter(
        (s) => s.status === 'login_required' || s.status === 'captcha_required',
      ),
    [result],
  );

  const renderCard = (card: DiscoveryJobCard) => (
    <div className="ag-disc-card" key={card.id}>
      <Checkbox
        checked={selectedUrls.includes(card.apply_url)}
        onChange={(event) => toggleSelected(card.apply_url, event.target.checked)}
      />
      <div className="ag-disc-main">
        <div className="ag-disc-title">
          <span>{card.title}</span>
          {card.login_required ? (
            <Tag bordered={false} color="orange" style={{ marginInlineEnd: 0 }}>
              需登录渠道
            </Tag>
          ) : null}
        </div>
        <div className="ag-disc-company">{card.company_name}</div>
        <div className="ag-disc-meta">
          <span>{card.location || '地点不限'}</span>
          {card.batch_name ? <span>{card.batch_name}</span> : null}
          <Tag bordered={false} style={{ marginInlineEnd: 0 }}>
            {card.source_name}
          </Tag>
          {card.job_id ? (
            <Tag bordered={false} color="success" style={{ marginInlineEnd: 0 }}>
              已收录
            </Tag>
          ) : null}
          {card.observed_at ? <span>{formatDateTime(card.observed_at)}</span> : null}
        </div>
      </div>
      <Space size={6} className="ag-disc-actions">
        <Button
          size="small"
          icon={<ExportOutlined />}
          onClick={() => void openLink(card.apply_url)}
        >
          查看
        </Button>
        <Button
          size="small"
          icon={<OrderedListOutlined />}
          onClick={() => setListTarget([card])}
        >
          加入清单
        </Button>
        <Button
          size="small"
          type="primary"
          icon={<SendOutlined />}
          onClick={() => setTaskTarget(card)}
        >
          发起投递
        </Button>
      </Space>
    </div>
  );

  const renderCards = (cards: DiscoveryJobCard[], emptyDescription: string) => {
    if (cards.length === 0) {
      return (
        <Empty
          style={{ padding: '32px 16px' }}
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={emptyDescription}
        />
      );
    }
    const visibleUrls = cards.map((card) => card.apply_url);
    const selectedVisibleCount = visibleUrls.filter((url) =>
      selectedUrls.includes(url),
    ).length;
    const allSelected = selectedVisibleCount === visibleUrls.length;
    const toggleAll = (checked: boolean) => {
      setSelectedUrls((prev) => {
        const next = new Set(prev);
        for (const url of visibleUrls) {
          if (checked) next.add(url);
          else next.delete(url);
        }
        return Array.from(next);
      });
    };
    return (
      <>
        <div className="ag-disc-toolbar">
          <Checkbox
            checked={allSelected}
            indeterminate={selectedVisibleCount > 0 && !allSelected}
            onChange={(event) => toggleAll(event.target.checked)}
          >
            全选本页
          </Checkbox>
          <span className="ag-muted">已选 {selectedCards.length} 条</span>
          <Button
            size="small"
            type="primary"
            icon={<OrderedListOutlined />}
            disabled={selectedCards.length === 0}
            onClick={() => setListTarget(selectedCards)}
          >
            批量加入投递清单
          </Button>
          {selectedCards.length > 0 ? (
            <Button size="small" type="link" onClick={() => setSelectedUrls([])}>
              清空选择
            </Button>
          ) : null}
        </div>
        <div className="ag-disc-list">{cards.map(renderCard)}</div>
      </>
    );
  };

  const resultsPanel = (
    <div className="ag-panel ag-table-card">
      {errorText ? (
        <Alert type="error" showIcon message={errorText} style={{ margin: 16 }} />
      ) : null}
      {pendingLogin.length > 0 ? (
        <Alert
          type="warning"
          showIcon
          style={{ margin: 16 }}
          message="需要你本人完成登录或安全验证"
          description={
            <div>
              {pendingLogin.map((s) => (
                <div key={s.source_id}>
                  {s.source_name}：{s.message}
                </div>
              ))}
              <div style={{ marginTop: 6 }}>
                请在弹出的可见浏览器窗口中由你本人完成操作，系统不会代替登录、不会自动点击或投递。
              </div>
            </div>
          }
          action={
            <Button
              size="small"
              type="primary"
              loading={searching}
              onClick={() => void runSearch()}
            >
              已完成登录，继续搜索
            </Button>
          }
        />
      ) : null}
      {searching && !result ? (
        <div style={{ padding: 16 }}>
          <Skeleton active paragraph={{ rows: 5 }} />
        </div>
      ) : result ? (
        <>
          {result.sources.length > 0 ? (
            <div className="ag-disc-status-tags">
              {result.sources.map((s) => {
                const meta = STATUS_META[s.status] ?? { label: s.status };
                return (
                  <Tooltip key={s.source_id} title={s.message || meta.label}>
                    <Tag bordered={false} color={meta.color}>
                      {s.source_name}：{meta.label}
                      {s.count > 0 ? ` ${s.count} 条` : ''}
                    </Tag>
                  </Tooltip>
                );
              })}
            </div>
          ) : null}
          <div className="ag-disc-summary">
            共 {result.total} 条岗位
            {result.saved_count > 0
              ? ` · 新收录 ${result.saved_count} 条到本地岗位库`
              : ' · 均已收录到本地岗位库'}
            {result.query.keyword ? ` · 关键词「${result.query.keyword}」` : ''}
            {result.query.city ? ` · 城市「${result.query.city}」` : ''}
          </div>
          {renderCards(
            result.items,
            '本次检索没有获取到岗位。可查看上方渠道状态，或调整渠道后重试。',
          )}
        </>
      ) : (
        <Empty
          style={{ padding: '40px 16px' }}
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="输入关键词或城市，点击「搜索岗位」开始检索各招聘渠道的网申岗位。"
        />
      )}
    </div>
  );

  const savedPanel = (
    <div className="ag-panel ag-table-card">
      {savedQuery.isLoading && !savedQuery.data ? (
        <div style={{ padding: 16 }}>
          <Skeleton active paragraph={{ rows: 4 }} />
        </div>
      ) : savedQuery.error && !savedQuery.data ? (
        <div style={{ padding: 16 }}>
          <Alert
            type="error"
            showIcon
            message="无法加载本地岗位库"
            description={describeApiError(savedQuery.error)}
          />
        </div>
      ) : savedItems.length === 0 ? (
        <Empty
          style={{ padding: '40px 16px' }}
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="还没有收录岗位。搜索后会自动按官方链接去重收录到本地岗位库。"
        />
      ) : (
        <>
          <div className="ag-disc-summary">
            本地岗位库共 {savedItems.length} 条已收录网申岗位（按采集时间倒序）
          </div>
          {renderCards(savedItems, '还没有收录岗位。搜索后会自动按官方链接去重收录到本地岗位库。')}
        </>
      )}
    </div>
  );

  return (
    <>
      <PageHeader
        title="找工作"
        subtitle="汇总主流招聘渠道的网申岗位：可直接「加入投递清单」或「发起投递」；只读检索，不代替登录、不自动提交。"
        actions={
          <Button
            icon={<ReloadOutlined />}
            loading={sourcesQuery.isFetching || savedQuery.isFetching}
            onClick={() => {
              void sourcesQuery.refetch();
              void savedQuery.refetch();
            }}
          >
            刷新
          </Button>
        }
      />

      <div className="ag-panel ag-disc-search-panel">
        <div className="ag-disc-search-row">
          <Input
            allowClear
            value={keyword}
            onChange={(event) => setKeyword(event.target.value)}
            onPressEnter={() => void runSearch()}
            placeholder="搜索岗位或公司名，例如：后端 / 产品 / 星海科技"
            style={{ width: 320 }}
          />
          <Input
            allowClear
            value={city}
            onChange={(event) => setCity(event.target.value)}
            onPressEnter={() => void runSearch()}
            placeholder="城市（可选），例如：深圳"
            style={{ width: 170 }}
          />
          <Select
            value={limit}
            onChange={setLimit}
            aria-label="最多读取条数"
            style={{ width: 150 }}
            options={[
              { value: 50, label: '最多读取 50 条' },
              { value: 100, label: '最多读取 100 条' },
              { value: 200, label: '最多读取 200 条' },
            ]}
          />
          <Button
            type="primary"
            icon={<SearchOutlined />}
            loading={searching}
            onClick={() => void runSearch()}
          >
            搜索岗位
          </Button>
          <span className="ag-muted">只读检索 · 不自动投递</span>
        </div>

        {sourcesQuery.isLoading && sources.length === 0 ? (
          <Skeleton active paragraph={{ rows: 2 }} style={{ marginTop: 12 }} />
        ) : sourcesQuery.error && sources.length === 0 ? (
          <Alert
            type="error"
            showIcon
            style={{ marginTop: 12 }}
            message="无法加载招聘渠道"
            description={describeApiError(sourcesQuery.error)}
          />
        ) : (
          <div className="ag-disc-source-groups">
            {groupedSources.map((group) => (
              <div className="ag-disc-source-row" key={group.key}>
                <span className="ag-disc-source-label">{group.label}</span>
                <div className="ag-disc-source-tags">
                  {group.items.map((source) => {
                    if (!source.searchable) {
                      return (
                        <Tooltip key={source.id} title={source.notes}>
                          {source.homepage ? (
                            <Button
                              size="small"
                              type="link"
                              style={{ paddingInline: 4 }}
                              onClick={() => void openLink(source.homepage)}
                            >
                              {source.name}
                            </Button>
                          ) : (
                            <Tag bordered={false}>{source.name}</Tag>
                          )}
                        </Tooltip>
                      );
                    }
                    const checked = (selectedIds ?? []).includes(source.id);
                    return (
                      <Tooltip key={source.id} title={source.notes}>
                        <Tag.CheckableTag
                          checked={checked}
                          onChange={(next) => toggleSource(source.id, next)}
                        >
                          {source.name}
                          {source.verified
                            ? source.id.startsWith('mock-')
                              ? ''
                              : ' · 已实测'
                            : ' · 实验'}
                        </Tag.CheckableTag>
                      </Tooltip>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        )}

        <Alert
          style={{ marginTop: 12 }}
          type="info"
          showIcon
          message="只读说明"
          description="公开来源直接读取公开页面；勾选「需登录来源」后会打开独立可见浏览器窗口，请由你本人完成登录或安全验证，再点击「已完成登录，继续搜索」。登录状态仅保存在本机独立 profile，系统不会代替登录、不会自动点击或提交任何申请。"
        />
      </div>

      <Tabs
        activeKey={activeTab}
        onChange={(key) => setActiveTab(key as 'results' | 'saved')}
        items={[
          {
            key: 'results',
            label: `搜索结果${result ? `（${result.total}）` : ''}`,
            children: resultsPanel,
          },
          {
            key: 'saved',
            label: `本地岗位库${savedItems.length > 0 ? `（${savedItems.length}）` : ''}`,
            children: savedPanel,
          },
        ]}
      />

      <AddToApplicationListModal
        open={listTarget !== null}
        jobs={listTarget ?? []}
        onClose={() => setListTarget(null)}
        onAdded={() => setSelectedUrls([])}
      />

      <CreateTaskModal
        open={taskTarget !== null}
        initialValues={
          taskTarget
            ? {
                apply_url: taskTarget.apply_url,
                company_name: taskTarget.company_name,
                title: taskTarget.title,
              }
            : undefined
        }
        onClose={() => setTaskTarget(null)}
        onCreated={(taskId) => {
          setTaskTarget(null);
          setFocusTaskId(taskId);
          navigate(`tasks/${taskId}`);
        }}
      />
    </>
  );
}
