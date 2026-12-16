import { useEffect, useRef, useState } from 'react';
import { Alert, App, Button, Skeleton, Table, Tag } from 'antd';
import type { TableProps } from 'antd';
import { CheckOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type { ResumeVersionSummary, UploadResumeResult } from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { invalidateResumeQueries, useResumeDetail, useResumes } from '../api/hooks';
import { navigate } from '../state/route';
import { formatBytes, formatDateTime, shortId } from '../utils/format';

const PARSE_STATUS_META: Record<string, { label: string; color?: string }> = {
  parsed: { label: '已解析', color: 'success' },
  needs_manual_input: { label: '需手动补充', color: 'warning' },
  failed: { label: '解析失败', color: 'error' },
};

function MaskBadge({ value }: { value: string }) {
  if (value === '[SENSITIVE_MASKED]') {
    return (
      <Tag bordered={false} color="purple">
        已加密脱敏
      </Tag>
    );
  }
  return <Tag bordered={false}>公开</Tag>;
}

export function ResumesPage() {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const resumesQuery = useResumes();
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [selectedResumeId, setSelectedResumeId] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [lastUploadResult, setLastUploadResult] = useState<UploadResumeResult | null>(null);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [confirmingAll, setConfirmingAll] = useState(false);

  const resumes = resumesQuery.data?.items ?? [];
  const detailQuery = useResumeDetail(selectedResumeId);
  const detail = detailQuery.data;
  const pendingFields = detail?.pending_fields ?? [];

  useEffect(() => {
    if (selectedResumeId !== null) return;
    if (resumes.length > 0) {
      setSelectedResumeId(resumes[0].resume_id);
    }
  }, [resumes, selectedResumeId]);

  const refreshAll = () => {
    void resumesQuery.refetch();
    if (selectedResumeId) void detailQuery.refetch();
  };

  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    setUploadError(null);
    if (!file.name.toLowerCase().endsWith('.pdf') && file.type !== 'application/pdf') {
      setUploadError('只支持上传 PDF 格式的简历文件。');
      return;
    }
    setUploading(true);
    try {
      const buffer = await file.arrayBuffer();
      const res = await getBridge().uploadResume({
        fileName: file.name,
        mimeType: 'application/pdf',
        bytes: new Uint8Array(buffer),
      });
      if (!res.ok) {
        setUploadError(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      setLastUploadResult(res.data);
      setSelectedResumeId(res.data.resume_id);
      invalidateResumeQueries(qc);
      void qc.invalidateQueries({ queryKey: ['resume', res.data.resume_id] });
      if (res.data.parse_status === 'parsed') {
        message.success(
          res.data.pending_revision_ids.length > 0
            ? `简历已解析，发现 ${res.data.pending_revision_ids.length} 个待确认字段`
            : '简历已解析，没有需要确认的新字段',
        );
      } else if (res.data.parse_status === 'needs_manual_input') {
        message.warning('简历文本不足，部分字段需要手动补充；已提取的字段已列出待确认');
      } else {
        message.warning('简历解析失败，未生成任何档案事实；请检查 PDF 或手动维护档案');
      }
    } catch (exc) {
      setUploadError(describeApiError(exc));
    } finally {
      setUploading(false);
    }
  };

  const confirmRevision = async (revisionId: string) => {
    if (confirmingId || confirmingAll) return;
    setConfirmingId(revisionId);
    try {
      const res = await getBridge().confirmProfileRevision(revisionId);
      if (res.ok) {
        message.success(`已确认字段 ${res.data.field_key}，写入个人档案`);
        invalidateResumeQueries(qc);
        if (selectedResumeId) {
          void qc.invalidateQueries({ queryKey: ['resume', selectedResumeId] });
        }
      } else {
        message.error(describeApiError(new ApiClientError(res.status, res.error)));
      }
    } catch (exc) {
      message.error(describeApiError(exc));
    } finally {
      setConfirmingId(null);
    }
  };

  const confirmAll = async () => {
    if (!selectedResumeId || pendingFields.length === 0 || confirmingAll) return;
    setConfirmingAll(true);
    let done = 0;
    const failures: string[] = [];
    for (const field of pendingFields) {
      try {
        const res = await getBridge().confirmProfileRevision(field.revision_id);
        if (res.ok) {
          done += 1;
        } else {
          failures.push(
            `${field.field_key}: ${describeApiError(new ApiClientError(res.status, res.error))}`,
          );
        }
      } catch (exc) {
        failures.push(`${field.field_key}: ${describeApiError(exc)}`);
      }
    }
    setConfirmingAll(false);
    invalidateResumeQueries(qc);
    if (selectedResumeId) {
      void qc.invalidateQueries({ queryKey: ['resume', selectedResumeId] });
    }
    if (failures.length === 0) {
      message.success(`已确认 ${done} 个字段并更新个人档案`);
    } else {
      message.warning(`已确认 ${done} 个字段，${failures.length} 个失败：${failures.join('；')}`);
    }
  };

  const resumeColumns: TableProps<ResumeVersionSummary>['columns'] = [
    {
      title: '简历文件',
      key: 'name',
      render: (_value, row) => (
        <div>
          <div className="ag-task-cell-title">{row.display_name}</div>
          <div className="ag-task-cell-id">{row.resume_id}</div>
        </div>
      ),
    },
    {
      title: '解析状态',
      key: 'parse_status',
      width: 120,
      render: (_value, row) => {
        const meta = PARSE_STATUS_META[row.parse_status] ?? { label: row.parse_status };
        return (
          <Tag bordered={false} color={meta.color} style={{ marginInlineEnd: 0 }}>
            {meta.label}
          </Tag>
        );
      },
    },
    {
      title: '待确认字段',
      key: 'pending_count',
      width: 110,
      render: (_value, row) =>
        row.pending_count > 0 ? (
          <Tag bordered={false} color="warning" style={{ marginInlineEnd: 0 }}>
            {row.pending_count} 项
          </Tag>
        ) : (
          <span className="ag-muted">0</span>
        ),
    },
    {
      title: '页数 / 大小',
      key: 'size',
      width: 120,
      render: (_value, row) => (
        <span className="ag-muted">
          {row.page_count ?? '—'} 页 · {formatBytes(row.size_bytes)}
        </span>
      ),
    },
    {
      title: '上传时间',
      dataIndex: 'created_at',
      width: 160,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '',
      key: 'action',
      width: 72,
      align: 'right',
      render: (_value, row) => (
        <Button
          type="link"
          size="small"
          style={{ paddingInline: 0 }}
          onClick={(event) => {
            event.stopPropagation();
            setSelectedResumeId(row.resume_id);
          }}
        >
          查看
        </Button>
      ),
    },
  ];

  return (
    <>
      <PageHeader
        title="我的简历"
        subtitle="上传 PDF 简历并逐项确认解析字段；重复导入仅展示差异，不会静默覆盖已确认信息。"
        actions={
          <>
            <Button icon={<ReloadOutlined />} onClick={refreshAll} loading={resumesQuery.isFetching}>
              刷新
            </Button>
            <Button
              type="primary"
              icon={<UploadOutlined />}
              loading={uploading}
              onClick={() => fileInputRef.current?.click()}
            >
              上传 PDF 简历
            </Button>
            <input
              ref={fileInputRef}
              type="file"
              accept=".pdf,application/pdf"
              className="ag-hidden-file"
              data-testid="resume-file-input"
              onChange={(event) => void handleFileChange(event)}
            />
          </>
        }
      />

      {uploadError ? (
        <Alert
          type="error"
          showIcon
          closable
          onClose={() => setUploadError(null)}
          message="简历上传失败"
          description={uploadError}
          style={{ marginBottom: 14 }}
        />
      ) : null}

      <div className="ag-panel" style={{ marginBottom: 14 }}>
        <div className="ag-panel-head">
          <h2 className="ag-panel-title">简历版本</h2>
          <span className="ag-panel-meta">{resumes.length} 份</span>
        </div>
        <div className="ag-panel-body flush">
          {resumesQuery.isLoading && !resumesQuery.data ? (
            <div style={{ padding: 14 }}>
              <Skeleton active paragraph={{ rows: 3 }} title={false} />
            </div>
          ) : resumesQuery.error && !resumesQuery.data ? (
            <div style={{ padding: 14 }}>
              <Alert
                type="error"
                showIcon
                message="无法加载简历列表"
                description={describeApiError(resumesQuery.error)}
              />
            </div>
          ) : resumes.length === 0 ? (
            <div className="ag-empty-inline">
              尚未上传简历。点击右上角「上传 PDF 简历」导入合成 PDF 或真实的脱敏简历。
            </div>
          ) : (
            <Table<ResumeVersionSummary>
              rowKey="resume_id"
              size="small"
              pagination={false}
              loading={resumesQuery.isFetching}
              columns={resumeColumns}
              dataSource={resumes}
              onRow={(row) => ({
                onClick: () => setSelectedResumeId(row.resume_id),
                style: { cursor: 'pointer' },
              })}
              rowClassName={(row) => (row.resume_id === selectedResumeId ? 'ag-row-selected' : '')}
            />
          )}
        </div>
      </div>

      {selectedResumeId ? (
        <div className="ag-panel">
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">解析结果与待确认字段</h2>
            <span className="ag-panel-meta">
              {pendingFields.length > 0 ? `${pendingFields.length} 项待确认` : '已全部确认'}
            </span>
          </div>
          <div className="ag-panel-body">
            {detailQuery.isLoading && !detail ? (
              <Skeleton active paragraph={{ rows: 5 }} />
            ) : detailQuery.error && !detail ? (
              <Alert
                type="error"
                showIcon
                message="无法加载简历解析结果"
                description={describeApiError(detailQuery.error)}
              />
            ) : detail ? (
              <>
                <div className="ag-selected-task-bar" style={{ marginBottom: 12 }}>
                  <div className="ag-selected-task-main">
                    <div className="ag-selected-task-title">{detail.display_name}</div>
                    <div className="ag-selected-task-sub">
                      版本 <span className="ag-mono">{detail.resume_id}</span> ·{' '}
                      {formatBytes(detail.size_bytes)} · SHA-256{' '}
                      <span className="ag-mono">{shortId(detail.sha256, 16)}</span> · 上传于{' '}
                      {formatDateTime(detail.created_at)}
                    </div>
                  </div>
                  <Tag
                    bordered={false}
                    color={(PARSE_STATUS_META[detail.parse_status] ?? {}).color}
                    style={{ marginInlineEnd: 0 }}
                  >
                    {(PARSE_STATUS_META[detail.parse_status] ?? { label: detail.parse_status }).label}
                  </Tag>
                  {pendingFields.length > 0 ? (
                    <Button
                      type="primary"
                      icon={<CheckOutlined />}
                      loading={confirmingAll}
                      disabled={confirmingAll || confirmingId !== null}
                      onClick={() => void confirmAll()}
                    >
                      全部确认（{pendingFields.length}）
                    </Button>
                  ) : null}
                </div>

                {lastUploadResult && lastUploadResult.resume_id === detail.resume_id ? (
                  <Alert
                    type={lastUploadResult.diffs.length > 0 ? 'warning' : 'info'}
                    showIcon
                    style={{ marginBottom: 12 }}
                    message={`本次导入：待确认 ${lastUploadResult.pending_revision_ids.length} 项 · 跳过相同 ${lastUploadResult.skipped_identical.length} 项 · 差异 ${lastUploadResult.diffs.length} 项`}
                    description={
                      lastUploadResult.diffs.length > 0 ? (
                        <div>
                          <div style={{ marginBottom: 6 }}>
                            检测到与现有档案的差异（已确认字段不会被覆盖，请逐项确认或修订）：
                          </div>
                          {lastUploadResult.diffs.map((diff) => (
                            <div className="ag-kv" key={`${diff.entity_key}.${diff.field_key}`}>
                              <span className="k">
                                {diff.entity_key}.{diff.field_key}
                              </span>
                              <span className="v">
                                现有 {diff.existing_masked ?? '未设置'} → 导入{' '}
                                {diff.incoming_masked ?? '—'}
                              </span>
                            </div>
                          ))}
                        </div>
                      ) : undefined
                    }
                  />
                ) : null}

                {pendingFields.length === 0 ? (
                  <div>
                    <Alert
                      type="success"
                      showIcon
                      message="该简历版本的解析字段已全部确认（或没有可自动提取的新字段）"
                      description="已确认的事实可在个人档案中查看与修订，并会在后续投递任务中自动复用。"
                      style={{ marginBottom: 12 }}
                    />
                    <Button onClick={() => navigate('profile')}>查看个人档案</Button>
                  </div>
                ) : (
                  <Table
                    size="small"
                    rowKey="revision_id"
                    pagination={false}
                    dataSource={pendingFields}
                    columns={[
                      {
                        title: '实体 / 字段',
                        key: 'field',
                        render: (_value, row) => (
                          <div>
                            <div className="ag-task-cell-title">{row.field_key}</div>
                            <div className="ag-task-cell-id">{row.entity_key}</div>
                          </div>
                        ),
                      },
                      {
                        title: '敏感级别',
                        key: 'sensitivity',
                        width: 110,
                        render: (_value, row) => <MaskBadge value={row.masked_value} />,
                      },
                      {
                        title: '脱敏值',
                        key: 'masked_value',
                        render: (_value, row) => (
                          <span className="ag-mono">{row.masked_value}</span>
                        ),
                      },
                      {
                        title: '状态',
                        dataIndex: 'status',
                        width: 90,
                        render: (value: string) => (
                          <Tag bordered={false} color="geekblue" style={{ marginInlineEnd: 0 }}>
                            {value === 'pending' ? '待确认' : value}
                          </Tag>
                        ),
                      },
                      {
                        title: '',
                        key: 'action',
                        width: 92,
                        align: 'right',
                        render: (_value, row) => (
                          <Button
                            size="small"
                            type="primary"
                            loading={confirmingId === row.revision_id}
                            disabled={confirmingAll || confirmingId !== null}
                            onClick={() => void confirmRevision(row.revision_id)}
                          >
                            确认
                          </Button>
                        ),
                      },
                    ]}
                  />
                )}
              </>
            ) : null}
          </div>
        </div>
      ) : null}
    </>
  );
}
