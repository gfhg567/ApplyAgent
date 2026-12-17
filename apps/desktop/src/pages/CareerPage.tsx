import { useCallback, useEffect, useMemo, useState } from 'react';
import { Alert, App, Button, Input, Progress, Select, Skeleton, Tag, Typography } from 'antd';
import {
  BulbOutlined,
  CompassOutlined,
  FileSearchOutlined,
  ReloadOutlined,
  StarOutlined,
} from '@ant-design/icons';
import type {
  CareerAnalysisInput,
  CareerJobRecommendationResult,
  CareerMatchResult,
  CareerOptimizeResult,
} from '../../shared/protocol';
import { PageHeader } from '../components/PageHeader';
import { ApiClientError, describeApiError, getBridge } from '../api/bridge';
import { jobHeadline, useJobsMap, useTasksOverview } from '../api/hooks';
import { useFocusTask } from '../state/focusTask';
import { navigate } from '../state/route';
import { formatDateTime } from '../utils/format';

const LEVEL_COLOR: Record<string, string> = {
  high: '#16a34a',
  medium: '#d97706',
  low: '#dc2626',
};

const PRIORITY_META: Record<string, { label: string; color: string }> = {
  high: { label: '高优先级', color: 'error' },
  medium: { label: '中优先级', color: 'warning' },
  low: { label: '低优先级', color: 'default' },
};

const CUSTOM_TARGET = '__custom__';

function scoreColor(level: string): string {
  return LEVEL_COLOR[level] ?? '#6b7280';
}

function StatusTag({ status }: { status: string }) {
  if (status === 'good') {
    return (
      <Tag bordered={false} color="success" style={{ marginInlineEnd: 0 }}>
        已就绪
      </Tag>
    );
  }
  if (status === 'missing') {
    return (
      <Tag bordered={false} color="error" style={{ marginInlineEnd: 0 }}>
        缺失
      </Tag>
    );
  }
  return (
    <Tag bordered={false} color="warning" style={{ marginInlineEnd: 0 }}>
      待完善
    </Tag>
  );
}

export function CareerPage() {
  const { message } = App.useApp();
  const { setFocusTaskId } = useFocusTask();
  const tasksQuery = useTasksOverview();
  const jobsMap = useJobsMap();

  const [target, setTarget] = useState<string>(CUSTOM_TARGET);
  const [jdText, setJdText] = useState('');
  const [matching, setMatching] = useState(false);
  const [optimizing, setOptimizing] = useState(false);
  const [recLoading, setRecLoading] = useState(true);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [matchResult, setMatchResult] = useState<CareerMatchResult | null>(null);
  const [optimizeResult, setOptimizeResult] = useState<CareerOptimizeResult | null>(null);
  const [recResult, setRecResult] = useState<CareerJobRecommendationResult | null>(null);

  const tasks = tasksQuery.data?.items ?? [];
  const targetOptions = useMemo(() => {
    const options: Array<{ value: string; label: string }> = [];
    for (const task of tasks.slice(0, 30)) {
      const job = jobsMap.get(task.job_ref);
      const headline = jobHeadline(job, task.job_ref);
      options.push({
        value: `task:${task.task_id}`,
        label: `投递任务 · ${headline.company} · ${headline.title}`,
      });
    }
    const seenJobIds = new Set<string>();
    for (const job of jobsMap.values()) {
      if (seenJobIds.has(job.id)) continue;
      seenJobIds.add(job.id);
      options.push({
        value: `job:${job.id}`,
        label: `岗位库 · ${job.company_name} · ${job.title}${job.location ? ` · ${job.location}` : ''}`,
      });
    }
    options.push({ value: CUSTOM_TARGET, label: '自定义：仅粘贴 JD 文本' });
    return options;
  }, [tasks, jobsMap]);

  const buildInput = useCallback((): CareerAnalysisInput | null => {
    const input: CareerAnalysisInput = {};
    if (target.startsWith('task:')) {
      input.task_id = target.slice('task:'.length);
    } else if (target.startsWith('job:')) {
      input.job_id = target.slice('job:'.length);
    }
    const trimmedJd = jdText.trim();
    if (trimmedJd) input.jd_text = trimmedJd;
    if (!input.task_id && !input.job_id && !input.jd_text) {
      message.warning('请选择本地岗位/任务，或粘贴岗位 JD 文本后再分析。');
      return null;
    }
    return input;
  }, [target, jdText, message]);

  const loadRecommendations = useCallback(async () => {
    setRecLoading(true);
    try {
      const res = await getBridge().listCareerJobRecommendations({ limit: 8 });
      if (!res.ok) {
        throw new ApiClientError(res.status, res.error);
      }
      setRecResult(res.data);
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setRecLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadRecommendations();
  }, [loadRecommendations]);

  const runMatch = async () => {
    const input = buildInput();
    if (!input || matching) return;
    setMatching(true);
    setErrorText(null);
    try {
      const res = await getBridge().matchCareerJob(input);
      if (!res.ok) throw new ApiClientError(res.status, res.error);
      setMatchResult(res.data);
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setMatching(false);
    }
  };

  const runOptimize = async () => {
    const input = buildInput();
    if (!input || optimizing) return;
    setOptimizing(true);
    setErrorText(null);
    try {
      const res = await getBridge().optimizeResume(input);
      if (!res.ok) throw new ApiClientError(res.status, res.error);
      setOptimizeResult(res.data);
    } catch (exc) {
      setErrorText(describeApiError(exc));
    } finally {
      setOptimizing(false);
    }
  };

  const openRecommendation = (jobId: string, taskId: string | null) => {
    if (taskId) {
      setFocusTaskId(taskId);
      navigate(`tasks/${taskId}`);
      return;
    }
    navigate('companies');
    void jobId;
  };

  return (
    <>
      <PageHeader
        title="求职规划"
        subtitle="简历/JD 匹配 · 简历优化建议 · 本地岗位推荐（仅基于已确认资料，不编造经历）"
      />

      {errorText ? (
        <Alert
          type="error"
          showIcon
          message={errorText}
          closable
          onClose={() => setErrorText(null)}
          style={{ marginBottom: 12 }}
        />
      ) : null}

      <div className="ag-panel" style={{ marginBottom: 14 }}>
        <div className="ag-panel-head">
          <h2 className="ag-panel-title">
            <FileSearchOutlined /> 选择目标岗位或粘贴 JD
          </h2>
          <span className="ag-panel-meta">不会自动修改你的简历、档案或记忆</span>
        </div>
        <div className="ag-panel-body ag-career-form">
          <Select
            value={target}
            onChange={setTarget}
            options={targetOptions}
            style={{ width: '100%' }}
            showSearch
            optionFilterProp="label"
            aria-label="选择目标岗位或任务"
          />
          <Input.TextArea
            value={jdText}
            onChange={(event) => setJdText(event.target.value)}
            placeholder="可选：粘贴岗位 JD 文本（任职要求、岗位职责等），匹配会更准确"
            autoSize={{ minRows: 4, maxRows: 9 }}
            maxLength={6000}
            showCount
            aria-label="岗位 JD 文本"
          />
          <div className="ag-career-form-actions">
            <Button
              type="primary"
              icon={<FileSearchOutlined />}
              loading={matching}
              onClick={() => void runMatch()}
            >
              开始匹配
            </Button>
            <Button
              icon={<BulbOutlined />}
              loading={optimizing}
              onClick={() => void runOptimize()}
            >
              生成简历优化建议
            </Button>
          </div>
        </div>
      </div>

      {matching || matchResult ? (
        <div className="ag-panel" style={{ marginBottom: 14 }}>
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">简历 / JD 匹配结果</h2>
            {matchResult ? (
              <span className="ag-panel-meta">
                {matchResult.target.company
                  ? `${matchResult.target.company} · ${matchResult.target.title}`
                  : '自定义 JD'}
              </span>
            ) : null}
          </div>
          <div className="ag-panel-body">
            {matching && !matchResult ? (
              <Skeleton active paragraph={{ rows: 5 }} />
            ) : matchResult ? (
              <>
                <div className="ag-career-score-row">
                  <div className="ag-career-score-block">
                    <div
                      className="ag-career-score-value"
                      style={{ color: scoreColor(matchResult.level) }}
                    >
                      {matchResult.score}
                      <span className="ag-career-score-unit">/ 100</span>
                    </div>
                    <Tag
                      bordered={false}
                      color={
                        matchResult.level === 'high'
                          ? 'success'
                          : matchResult.level === 'medium'
                            ? 'warning'
                            : 'error'
                      }
                    >
                      {matchResult.level_label}
                    </Tag>
                  </div>
                  <div className="ag-career-score-meta">
                    <Progress
                      percent={matchResult.score}
                      showInfo={false}
                      strokeColor={scoreColor(matchResult.level)}
                    />
                    <div className="ag-hint">{matchResult.score_note}</div>
                  </div>
                </div>

                <div className="ag-career-dimensions">
                  {matchResult.dimensions.map((dim) => (
                    <div key={dim.key} className="ag-career-dimension">
                      <div className="ag-career-dimension-head">
                        <span>{dim.label}</span>
                        <span className="ag-career-dimension-score">
                          {dim.applicable && dim.score !== null ? `${dim.score} 分` : '不适用'}
                        </span>
                      </div>
                      <Progress
                        percent={dim.applicable && dim.score !== null ? dim.score : 0}
                        showInfo={false}
                        size="small"
                        strokeColor={scoreColor(
                          dim.applicable && (dim.score ?? 0) >= 75
                            ? 'high'
                            : dim.applicable && (dim.score ?? 0) >= 50
                              ? 'medium'
                              : 'low',
                        )}
                      />
                      <div className="ag-hint">{dim.detail}</div>
                    </div>
                  ))}
                </div>

                <div className="ag-career-section">
                  <div className="ag-career-section-title">已命中关键词</div>
                  {matchResult.matched_keywords.length > 0 ? (
                    <div className="ag-career-tags">
                      {matchResult.matched_keywords.map((item) => (
                        <Tag key={`m-${item.keyword}`} color="success" bordered={false}>
                          {item.keyword}
                          {item.evidence && item.evidence.length > 0
                            ? ` · ${item.evidence[0]}`
                            : ''}
                        </Tag>
                      ))}
                    </div>
                  ) : (
                    <div className="ag-hint">暂未命中明确关键词</div>
                  )}
                </div>

                <div className="ag-career-section">
                  <div className="ag-career-section-title">待补强关键词</div>
                  {matchResult.missing_keywords.length > 0 ? (
                    <div className="ag-career-tags">
                      {matchResult.missing_keywords.map((item) => (
                        <Tag key={`x-${item.keyword}`} color="warning" bordered={false}>
                          {item.keyword}
                        </Tag>
                      ))}
                    </div>
                  ) : (
                    <div className="ag-hint">岗位关键词已基本覆盖</div>
                  )}
                  {matchResult.missing_keywords.length > 0 ? (
                    <div className="ag-hint" style={{ marginTop: 6 }}>
                      如确有相关能力，请确认后补充到个人档案；请勿在简历中虚构未具备的技能。
                    </div>
                  ) : null}
                </div>

                {matchResult.strengths.length > 0 ? (
                  <div className="ag-career-section">
                    <div className="ag-career-section-title">匹配亮点</div>
                    <ul className="ag-career-list">
                      {matchResult.strengths.map((item, index) => (
                        <li key={`s-${index}`}>{item}</li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {matchResult.gaps.length > 0 ? (
                  <div className="ag-career-section">
                    <div className="ag-career-section-title">差距提示</div>
                    <ul className="ag-career-list">
                      {matchResult.gaps.map((item, index) => (
                        <li key={`g-${index}`}>{item}</li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                <div className="ag-career-section">
                  <div className="ag-career-section-title">行动建议</div>
                  <ul className="ag-career-list">
                    {matchResult.suggestions.map((item, index) => (
                      <li key={`a-${index}`}>{item}</li>
                    ))}
                  </ul>
                </div>

                <div className="ag-panel-note">{matchResult.disclaimer}</div>
              </>
            ) : null}
          </div>
        </div>
      ) : null}

      {optimizing || optimizeResult ? (
        <div className="ag-panel" style={{ marginBottom: 14 }}>
          <div className="ag-panel-head">
            <h2 className="ag-panel-title">简历优化建议</h2>
            {optimizeResult?.readiness ? (
              <span className="ag-panel-meta">
                目标岗位匹配度 {optimizeResult.readiness.score} 分 ·{' '}
                {optimizeResult.readiness.level_label}
              </span>
            ) : (
              <span className="ag-panel-meta">通用简历体检</span>
            )}
          </div>
          <div className="ag-panel-body">
            {optimizing && !optimizeResult ? (
              <Skeleton active paragraph={{ rows: 5 }} />
            ) : optimizeResult ? (
              <>
                <div className="ag-career-section">
                  <div className="ag-career-section-title">档案模块检查</div>
                  <div className="ag-career-checks">
                    {optimizeResult.section_checks.map((check) => (
                      <div key={check.key} className="ag-career-check">
                        <div className="ag-career-check-head">
                          <span className="ag-career-check-label">{check.label}</span>
                          <StatusTag status={check.status} />
                        </div>
                        <div className="ag-hint">{check.detail}</div>
                      </div>
                    ))}
                  </div>
                </div>

                {optimizeResult.missing_keywords.length > 0 ? (
                  <div className="ag-career-section">
                    <div className="ag-career-section-title">目标岗位待补强关键词</div>
                    <div className="ag-career-tags">
                      {optimizeResult.missing_keywords.map((item) => (
                        <Tag key={`o-${item.keyword}`} color="warning" bordered={false}>
                          {item.keyword}
                        </Tag>
                      ))}
                    </div>
                  </div>
                ) : null}

                {optimizeResult.suggestions.length > 0 ? (
                  <div className="ag-career-section">
                    <div className="ag-career-section-title">优化建议</div>
                    <div className="ag-career-suggestions">
                      {optimizeResult.suggestions.map((item, index) => {
                        const meta = PRIORITY_META[item.priority] ?? {
                          label: item.priority,
                          color: 'default',
                        };
                        return (
                          <div key={`os-${index}`} className="ag-career-suggestion">
                            <div className="ag-career-suggestion-head">
                              <Tag bordered={false} color={meta.color}>
                                {meta.label}
                              </Tag>
                              <span className="ag-career-suggestion-title">{item.title}</span>
                            </div>
                            <div className="ag-career-suggestion-detail">{item.detail}</div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ) : null}

                {optimizeResult.draft_summary ? (
                  <div className="ag-career-section">
                    <div className="ag-career-section-title">自我评价草稿（仅由已确认事实拼接）</div>
                    <Typography.Paragraph
                      copyable={{ text: optimizeResult.draft_summary }}
                      className="ag-career-draft"
                    >
                      {optimizeResult.draft_summary}
                    </Typography.Paragraph>
                    <div className="ag-hint">
                      草稿不会自动保存；请核对后用「个人档案」页面自行修改，不要添加未确认的经历或技能。
                    </div>
                  </div>
                ) : null}

                {optimizeResult.bullets.length > 0 ? (
                  <div className="ag-career-section">
                    <div className="ag-career-section-title">现有内容逐项提示</div>
                    <div className="ag-career-bullets">
                      {optimizeResult.bullets.map((bullet) => (
                        <div key={bullet.field_key} className="ag-career-bullet">
                          <div className="ag-career-bullet-title">{bullet.label}</div>
                          <div className="ag-career-bullet-preview">{bullet.preview}</div>
                          <div className="ag-hint">{bullet.advice}</div>
                        </div>
                      ))}
                    </div>
                  </div>
                ) : null}

                {optimizeResult.strengths.length > 0 ? (
                  <div className="ag-career-section">
                    <div className="ag-career-section-title">现有优势</div>
                    <ul className="ag-career-list">
                      {optimizeResult.strengths.map((item, index) => (
                        <li key={`os-strength-${index}`}>{item}</li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                <div className="ag-panel-note">{optimizeResult.disclaimer}</div>
              </>
            ) : null}
          </div>
        </div>
      ) : null}

      <div className="ag-panel">
        <div className="ag-panel-head">
          <h2 className="ag-panel-title">
            <CompassOutlined /> 岗位推荐
          </h2>
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={recLoading}
            onClick={() => void loadRecommendations()}
          >
            刷新推荐
          </Button>
        </div>
        <div className="ag-panel-body">
          {recLoading && !recResult ? (
            <Skeleton active paragraph={{ rows: 4 }} />
          ) : recResult ? (
            <>
              <div className="ag-career-reco-meta">
                <span className="ag-hint">{recResult.guidance}</span>
                {recResult.search_keywords.length > 0 ? (
                  <div className="ag-career-tags" style={{ marginTop: 8 }}>
                    <span className="ag-hint">搜索关键词：</span>
                    {recResult.search_keywords.map((keyword) => (
                      <Tag key={`kw-${keyword}`} bordered={false}>
                        {keyword}
                      </Tag>
                    ))}
                  </div>
                ) : null}
              </div>

              {recResult.items.length === 0 ? (
                <div className="ag-empty-inline">暂无本地岗位可推荐</div>
              ) : (
                <div className="ag-career-reco-list">
                  {recResult.items.map((item) => (
                    <div key={item.job_id} className="ag-career-reco-card">
                      <div className="ag-career-reco-head">
                        <div className="ag-career-reco-title">
                          <StarOutlined style={{ color: scoreColor(item.level), marginRight: 6 }} />
                          {item.company_name} · {item.title}
                        </div>
                        <div
                          className="ag-career-reco-score"
                          style={{ color: scoreColor(item.level) }}
                        >
                          {item.score} 分 · {item.level_label}
                        </div>
                      </div>
                      <div className="ag-hint">
                        {[item.location, item.batch_name].filter(Boolean).join(' · ') || '地点/批次未提供'}
                        {item.observed_at ? ` · 收录于 ${formatDateTime(item.observed_at)}` : ''}
                      </div>
                      {item.matched_keywords.length > 0 ? (
                        <div className="ag-career-tags" style={{ marginTop: 6 }}>
                          {item.matched_keywords.map((keyword) => (
                            <Tag key={`${item.job_id}-${keyword}`} color="success" bordered={false}>
                              {keyword}
                            </Tag>
                          ))}
                        </div>
                      ) : null}
                      {item.reasons.length > 0 ? (
                        <ul className="ag-career-list" style={{ marginTop: 6 }}>
                          {item.reasons.map((reason, index) => (
                            <li key={`${item.job_id}-r-${index}`}>{reason}</li>
                          ))}
                        </ul>
                      ) : null}
                      <div className="ag-career-reco-actions">
                        {item.already_task_id ? (
                          <Button
                            size="small"
                            onClick={() => openRecommendation(item.job_id, item.already_task_id)}
                          >
                            已有任务 · 查看
                          </Button>
                        ) : (
                          <Button
                            size="small"
                            onClick={() => openRecommendation(item.job_id, null)}
                          >
                            去企业岗位
                          </Button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
              <div className="ag-panel-note">{recResult.disclaimer}</div>
            </>
          ) : null}
        </div>
      </div>
    </>
  );
}
