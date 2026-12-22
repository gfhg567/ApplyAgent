import { useMemo, useState } from 'react';
import { Alert, App, Button, Checkbox, Empty, Input, Space, Tag } from 'antd';
import {
  ExportOutlined,
  FileExcelOutlined,
  LinkOutlined,
  OrderedListOutlined,
  SendOutlined,
} from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type {
  DiscoveryImportResult,
  DiscoveryJobCard,
  ImportedDocJobItem,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { AddToApplicationListModal } from '../components/AddToApplicationListModal';
import { CreateTaskModal } from '../components/CreateTaskModal';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { useFocusTask } from '../state/focusTask';
import { navigate } from '../state/route';

function toDiscoveryCard(item: ImportedDocJobItem): DiscoveryJobCard {
  return {
    id: item.job_id,
    source_id: 'doc-import',
    source_name: item.referral_code ? `内推码 ${item.referral_code}` : '岗位表导入',
    source_group: 'public',
    company_name: item.company_name,
    title: item.title,
    location: item.location,
    batch_name: item.batch_name,
    external_id: '',
    apply_url: item.apply_url,
    job_id: item.job_id,
    login_required: false,
    observed_at: '',
  };
}

export function JobSheetImportPage() {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const { setFocusTaskId } = useFocusTask();

  const [docUrl, setDocUrl] = useState('');
  const [keyword, setKeyword] = useState('');
  const [city, setCity] = useState('');
  const [loadingDoc, setLoadingDoc] = useState(false);
  const [loadingFile, setLoadingFile] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [result, setResult] = useState<DiscoveryImportResult | null>(null);
  const [selectedUrls, setSelectedUrls] = useState<string[]>([]);
  const [listTarget, setListTarget] = useState<DiscoveryJobCard[] | null>(null);
  const [taskTarget, setTaskTarget] = useState<DiscoveryJobCard | null>(null);

  const items = useMemo(() => result?.items ?? [], [result]);
  const selectedCards = useMemo(
    () => items.filter((it) => selectedUrls.includes(it.apply_url)).map(toDiscoveryCard),
    [items, selectedUrls],
  );

  const invalidateJobs = () => {
    void qc.invalidateQueries({ queryKey: ['discovery', 'jobs'] });
    void qc.invalidateQueries({ queryKey: ['jobs'] });
  };

  const handleImportDoc = async () => {
    const trimmed = docUrl.trim();
    if (!/^https?:\/\//i.test(trimmed)) {
      message.warning('请输入以 http:// 或 https:// 开头的飞书文档/网页汇总链接');
      return;
    }
    setLoadingDoc(true);
    setErrorText(null);
    setSelectedUrls([]);
    try {
      const res = await getBridge().importDiscoveryDoc({
        url: trimmed,
        keyword: keyword.trim() || undefined,
        city: city.trim() || undefined,
        limit: 100,
      });
      if (!res.ok) throw new ApiClientError(res.status, res.error);
      setResult(res.data);
      invalidateJobs();
      if (res.data.status === 'ok') {
        message.success(
          `解析完成：共 ${res.data.matched_count} 条，新入库 ${res.data.newly_imported} 条` +
            (res.data.referral_codes_saved > 0
              ? `，已绑定 ${res.data.referral_codes_saved} 个内推码`
              : ''),
        );
      } else {
        message.info(res.data.message);
      }
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setLoadingDoc(false);
    }
  };

  const handleImportFile = async () => {
    setLoadingFile(true);
    setErrorText(null);
    setSelectedUrls([]);
    try {
      const res = await getBridge().importDiscoveryFile({
        keyword: keyword.trim() || undefined,
        city: city.trim() || undefined,
        limit: 100,
      });
      if (!res.ok) throw new ApiClientError(res.status, res.error);
      if (res.data.cancelled) return;
      setResult(res.data);
      invalidateJobs();
      if (res.data.status === 'ok') {
        message.success(
          `导入完成：共 ${res.data.matched_count} 条，新入库 ${res.data.newly_imported} 条` +
            (res.data.referral_codes_saved > 0
              ? `，已绑定 ${res.data.referral_codes_saved} 个内推码`
              : ''),
        );
      } else {
        message.info(res.data.message);
      }
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setLoadingFile(false);
    }
  };

  const toggleSelect = (url: string, checked: boolean) => {
    setSelectedUrls((prev) =>
      checked ? (prev.includes(url) ? prev : [...prev, url]) : prev.filter((u) => u !== url),
    );
  };

  const toggleSelectAll = (checked: boolean) => {
    setSelectedUrls(checked ? items.map((it) => it.apply_url) : []);
  };

  const openLink = async (url: string) => {
    try {
      const res = await getBridge().openExternalLink(url);
      if (!res.ok) throw new ApiClientError(res.status, res.error);
    } catch (exc) {
      message.error(describeApiError(exc));
    }
  };

  return (
    <div className="ag-page">
      <PageHeader
        title="飞书文档 / 本地表格导入"
        subtitle="粘贴飞书文档、飞书多维表格、腾讯文档、GitHub 汇总链接，或选择本地 Excel（含单元格超链接）/ CSV / Markdown，自动提取投递链接与内推码并增量去重。"
      />

      <div className="ag-card" style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <Input
              prefix={<LinkOutlined />}
              placeholder="粘贴飞书文档 / 多维表格 / 腾讯文档 / 招聘汇总网页链接（https://...）"
              value={docUrl}
              onChange={(e) => setDocUrl(e.target.value)}
              onPressEnter={() => void handleImportDoc()}
              style={{ flex: '1 1 360px' }}
              allowClear
            />
            <Input
              placeholder="可选：按岗位/公司筛选"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              style={{ width: 170 }}
              allowClear
            />
            <Input
              placeholder="可选：城市"
              value={city}
              onChange={(e) => setCity(e.target.value)}
              style={{ width: 110 }}
              allowClear
            />
          </div>

          <Space wrap>
            <Button
              type="primary"
              icon={<LinkOutlined />}
              loading={loadingDoc}
              onClick={() => void handleImportDoc()}
            >
              解析在线岗位文档
            </Button>
            <Button
              icon={<FileExcelOutlined />}
              loading={loadingFile}
              onClick={() => void handleImportFile()}
            >
              导入本地 Excel / CSV / Markdown
            </Button>
            <span style={{ fontSize: 12, color: 'var(--ag-text-3)' }}>
              重复导入同一份更新后的汇总表时会自动跳过已收录岗位；提取到的内推码会在自动填表时自动填入。
            </span>
          </Space>
        </div>
      </div>

      {errorText ? (
        <Alert
          type="error"
          showIcon
          message="导入失败"
          description={errorText}
          style={{ marginBottom: 16 }}
        />
      ) : null}

      {result && result.status !== 'ok' ? (
        <Alert
          type={result.status === 'login_required' ? 'warning' : 'info'}
          showIcon
          message={result.message}
          style={{ marginBottom: 16 }}
        />
      ) : null}

      {result && items.length > 0 ? (
        <div className="ag-card">
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              flexWrap: 'wrap',
              gap: 8,
              marginBottom: 12,
            }}
          >
            <Space wrap>
              <Checkbox
                checked={selectedUrls.length > 0 && selectedUrls.length === items.length}
                indeterminate={selectedUrls.length > 0 && selectedUrls.length < items.length}
                onChange={(e) => toggleSelectAll(e.target.checked)}
              >
                全选（{selectedUrls.length}/{items.length}）
              </Checkbox>
              <Tag color="blue">共解析 {result.total_found} 条</Tag>
              <Tag color="green">新入库 {result.newly_imported} 条</Tag>
              {result.skipped_existing > 0 ? (
                <Tag>增量跳过已存在 {result.skipped_existing} 条</Tag>
              ) : null}
              {result.referral_codes_saved > 0 ? (
                <Tag color="gold">自动绑定内推码 {result.referral_codes_saved} 个</Tag>
              ) : null}
            </Space>
            <Button
              type="primary"
              icon={<OrderedListOutlined />}
              disabled={selectedCards.length === 0}
              onClick={() => setListTarget(selectedCards)}
            >
              加入批量投递清单（{selectedCards.length}）
            </Button>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {items.map((item) => (
              <div
                key={item.job_id + item.apply_url}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 12,
                  padding: '10px 12px',
                  border: '1px solid var(--ag-border)',
                  borderRadius: 8,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'flex-start', gap: 10, minWidth: 0 }}>
                  <Checkbox
                    checked={selectedUrls.includes(item.apply_url)}
                    onChange={(e) => toggleSelect(item.apply_url, e.target.checked)}
                    style={{ marginTop: 2 }}
                  />
                  <div style={{ minWidth: 0 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <strong>{item.company_name}</strong>
                      <span>{item.title}</span>
                      {item.is_new ? <Tag color="green">新收录</Tag> : <Tag>已收录</Tag>}
                      {item.location ? <Tag>{item.location}</Tag> : null}
                      {item.batch_name ? <Tag>{item.batch_name}</Tag> : null}
                      {item.referral_code ? (
                        <Tag color="gold">内推码：{item.referral_code}</Tag>
                      ) : null}
                    </div>
                    <div
                      style={{
                        fontSize: 12,
                        color: 'var(--ag-text-3)',
                        marginTop: 4,
                        wordBreak: 'break-all',
                      }}
                    >
                      {item.apply_url}
                    </div>
                  </div>
                </div>
                <Space>
                  <Button
                    size="small"
                    icon={<ExportOutlined />}
                    onClick={() => void openLink(item.apply_url)}
                  >
                    官网
                  </Button>
                  <Button
                    size="small"
                    type="primary"
                    icon={<SendOutlined />}
                    onClick={() => setTaskTarget(toDiscoveryCard(item))}
                  >
                    投递
                  </Button>
                </Space>
              </div>
            ))}
          </div>
        </div>
      ) : !result ? (
        <div className="ag-card">
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="贴一条飞书/网页岗位汇总链接，或选择本地 Excel/CSV 表格即可批量解析入库"
          />
        </div>
      ) : null}

      <AddToApplicationListModal
        open={listTarget !== null && listTarget.length > 0}
        jobs={listTarget ?? []}
        onClose={() => setListTarget(null)}
        onAdded={() => {
          setListTarget(null);
          setSelectedUrls([]);
          navigate('lists');
        }}
      />

      <CreateTaskModal
        open={taskTarget !== null}
        initialValues={
          taskTarget
            ? {
                company_name: taskTarget.company_name,
                title: taskTarget.title,
                apply_url: taskTarget.apply_url,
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
    </div>
  );
}
