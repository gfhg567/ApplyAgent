import { useEffect, useRef, useState } from 'react';
import { Alert, App, Button, Skeleton, Table, Tag } from 'antd';
import type { TableProps } from 'antd';
import { CheckOutlined, ReloadOutlined, RobotOutlined, UploadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import type { ResumeVersionSummary, UploadResumeResult } from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { invalidateResumeQueries, useResumeDetail, useResumes } from '../api/hooks';
import { navigate } from '../state/route';
import { formatBytes, formatDateTime, shortId } from '../utils/format';
import {
  displayValue,
  fieldLabel,
  fieldLocation,
  groupLabel,
  isMaskedValue,
} from '../utils/display';

const PARSE_STATUS_META: Record<string, { label: string; color?: string }> = {
  parsed: { label: '已识别', color: 'success' },
  needs_manual_input: { label: '需手动补充', color: 'warning' },
  failed: { label: '识别失败', color: 'error' },
};

function MaskBadge({ value }: { value: string }) {
  if (isMaskedValue(value)) {
    return (
      <Tag bordered={false} color="purple">
        已加密保存
      </Tag>
    );
  }
  return <Tag bordered={false}>普通</Tag>;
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
  const [reparsing, setReparsing] = useState(false);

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

  const handleAiReparse = async () => {
    if (reparsing) return;
    setReparsing(true);
    setUploadError(null);
    try {
      const res = await getBridge().aiReparseResume();
      if (!res.ok) {
        message.error(describeApiError(new ApiClientError(res.status, res.error)));
        return;
      }
      if (!res.data.ok) {
        message.warning(res.data.error || 'AI 深度解析未提取到结构化内容');
        return;
      }
      invalidateResumeQueries(qc);
      void qc.invalidateQueries({ queryKey: ['profile-fields'] });
      message.success(res.data.message || `AI 已整理写入 ${res.data.updated_count} 项档案字段`);
    } catch (exc) {
      message.error(describeApiError(exc));
    } finally {
      setReparsing(false);
    }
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
            ? `简历识别完成，发现 ${res.data.pending_revision_ids.length} 项待确认信息`
            : '简历识别完成，没有需要确认的新信息',
        );
      } else if (res.data.parse_status === 'needs_manual_input') {
        message.warning('简历内容较少或为图片，无法自动识别全部信息，请在个人档案中手动补充');
      } else {
        message.warning('简历识别失败，请检查 PDF 文件或手动维护个人档案');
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
        message.success(`已确认「${fieldLabel(res.data.field_key)}」并保存到个人档案`);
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
            `${fieldLabel(field.field_key)}: ${describeApiError(new ApiClientError(res.status, res.error))}`,
          );
        }
      } catch (exc) {
        failures.push(`${fieldLabel(field.field_key)}: ${describeApiError(exc)}`);
      }
    }
    setConfirmingAll(false);
    invalidateResumeQueries(qc);
    if (selectedResumeId) {
      void qc.invalidateQueries({ queryKey: ['resume', selectedResumeId] });
    }
    if (failures.length === 0) {
      message.success(`已确认 ${done} 项信息并保存到个人档案`);
    } else {
      message.warning(`已确认 ${done} 项，${failures.length} 项保存失败：${failures.join('；')}`);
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
      title: '识别状态',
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
      title: '待确认信息',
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
        subtitle="上传 PDF 简历后，系统会自动识别个人信息；只有你确认后，才会写入个人档案。重复上传不会悄悄覆盖已确认的内容。"
        actions={
          <>
            <Button icon={<ReloadOutlined />} onClick={refreshAll} loading={resumesQuery.isFetching}>
              刷新
            </Button>
            <Button
              icon={<RobotOutlined />}
              loading={reparsing}
              disabled={resumes.length === 0}
              onClick={() => void handleAiReparse()}
            >
              AI 深度解析并整理档案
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
          <h2 className="ag-panel-title">已上传的简历</h2>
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
              还没有上传简历。点击右上角「上传 PDF 简历」添加你的简历（仅保存在本机）。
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
            <h2 className="ag-panel-title">简历识别结果</h2>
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
                message="无法加载简历识别结果"
                description={describeApiError(detailQuery.error)}
              />
            ) : detail ? (
              <>
                <div className="ag-selected-task-bar" style={{ marginBottom: 12 }}>
                  <div className="ag-selected-task-main">
                    <div className="ag-selected-task-title">{detail.display_name}</div>
                    <div className="ag-selected-task-sub">
                      {formatBytes(detail.size_bytes)} · 上传于 {formatDateTime(detail.created_at)} ·
                      文件编号 <span className="ag-mono">{shortId(detail.resume_id, 12)}</span>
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
                    message={`本次识别：待确认 ${lastUploadResult.pending_revision_ids.length} 项 · 相同已跳过 ${lastUploadResult.skipped_identical.length} 项 · 与现有档案不同 ${lastUploadResult.diffs.length} 项`}
                    description={
                      lastUploadResult.diffs.length > 0 ? (
                        <div>
                          <div style={{ marginBottom: 6 }}>
                            以下内容与已确认的个人档案不同（不会自动覆盖，请逐项确认或到个人档案中修改）：
                          </div>
                          {lastUploadResult.diffs.map((diff) => (
                            <div className="ag-kv" key={`${diff.entity_key}.${diff.field_key}`}>
                              <span className="k">{fieldLocation(diff.entity_key, diff.field_key)}</span>
                              <span className="v">
                                现有 {displayValue(diff.existing_masked)} → 识别到{' '}
                                {displayValue(diff.incoming_masked)}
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
                      message="该简历的识别信息已全部确认（或没有可自动识别的新信息）"
                      description="已确认的信息可以在个人档案中查看和修改，后续填表时会自动使用。如果发现缺少内容，可以到个人档案中补充。"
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
                        title: '信息项',
                        key: 'field',
                        render: (_value, row) => (
                          <div>
                            <div className="ag-task-cell-title">{fieldLabel(row.field_key)}</div>
                            <div className="ag-task-cell-id">{groupLabel(row.entity_key)}</div>
                          </div>
                        ),
                      },
                      {
                        title: '保护方式',
                        key: 'sensitivity',
                        width: 120,
                        render: (_value, row) => <MaskBadge value={row.masked_value} />,
                      },
                      {
                        title: '识别内容',
                        key: 'masked_value',
                        render: (_value, row) => (
                          <span>{displayValue(row.masked_value)}</span>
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
