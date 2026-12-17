import type { TaskEventFrame, TaskState } from '../../shared/protocol';
import { fieldLabel as displayFieldLabel } from './display';

export const TASK_STATE_ORDER: TaskState[] = [
  'queued',
  'running',
  'waiting_human',
  'paused',
  'review',
  'submitting',
  'verifying',
  'succeeded',
  'failed',
  'cancelled',
];

export const TASK_STATE_META: Record<TaskState, { label: string; color?: string }> = {
  queued: { label: '待执行' },
  running: { label: '执行中', color: 'processing' },
  waiting_human: { label: '待人工', color: 'warning' },
  paused: { label: '已暂停' },
  review: { label: '待审核', color: 'geekblue' },
  submitting: { label: '提交中', color: 'processing' },
  verifying: { label: '待核验', color: 'gold' },
  succeeded: { label: '成功', color: 'success' },
  failed: { label: '失败', color: 'error' },
  cancelled: { label: '已取消' },
};

export function stateLabel(state: string): string {
  return TASK_STATE_META[state as TaskState]?.label ?? state;
}

export const FORM_TYPE_LABELS: Record<string, string> = {
  standard: '标准表单',
  dynamic: '动态表单',
  multistep: '多步表单',
};

export const APPLICATION_RESULT_LABELS: Record<string, string> = {
  verified_success: '已核验成功',
  unknown: '待核验',
  failed: '未成功',
};

export const REMEMBER_SCOPE_LABELS: Record<string, string> = {
  task_only: '仅本次任务',
  job_scope: '仅当前岗位',
  profile: '长期保存（个人档案）',
};

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function formatClock(iso: string | null | undefined): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function formatRelative(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const diffSec = Math.max(0, Math.round((Date.now() - d.getTime()) / 1000));
  if (diffSec < 10) return '刚刚';
  if (diffSec < 60) return `${diffSec} 秒前`;
  const diffMin = Math.round(diffSec / 60);
  if (diffMin < 60) return `${diffMin} 分钟前`;
  const diffHour = Math.round(diffMin / 60);
  if (diffHour < 24) return `${diffHour} 小时前`;
  const diffDay = Math.round(diffHour / 24);
  if (diffDay < 7) return `${diffDay} 天前`;
  return formatDateTime(iso).slice(0, 10);
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function shortId(id: string, head = 8): string {
  if (id.length <= head + 6) return id;
  return `${id.slice(0, head)}…${id.slice(-4)}`;
}

export const EVENT_TYPE_LABELS: Record<string, string> = {
  'task.created': '任务已创建',
  'task.state_changed': '任务状态变更',
  'action.started': '开始执行动作',
  'action.verified': '填写内容已核对',
  'action.failed': '动作失败',
  'human.requested': '请求人工补充',
  'human.resolved': '人工请求已处理',
  'review.ready': '提交前确认清单已生成',
  'review.invalidated': '提交前确认已失效',
  'submission.intent': '提交意图已持久化',
  'submission.verified': '提交结果已核验',
  'submission.unknown': '提交结果未知（待核验）',
};

export function eventLabel(type: string): string {
  return EVENT_TYPE_LABELS[type] ?? type;
}

export function eventTone(type: string): '' | 'key' | 'ok' | 'warn' | 'err' {
  if (type === 'submission.verified' || type === 'review.ready') return 'ok';
  if (type === 'submission.unknown' || type === 'human.requested' || type === 'review.invalidated') {
    return 'warn';
  }
  if (type === 'action.failed' || type === 'submission.intent') return 'err';
  if (type === 'task.state_changed' || type === 'task.created' || type === 'human.resolved') {
    return 'key';
  }
  return '';
}

function readStr(payload: Record<string, unknown>, key: string): string | null {
  const v = payload[key];
  return typeof v === 'string' && v.length > 0 ? v : null;
}

export function describeEvent(frame: TaskEventFrame): string {
  const { event, data } = frame;
  const p = data.payload;
  if (event === 'task.state_changed') {
    const from = readStr(p, 'from_state');
    const to = readStr(p, 'to_state');
    if (from || to) {
      return `${stateLabel(from ?? '') || from || '—'} → ${stateLabel(to ?? '') || to || '—'}`;
    }
  }
  if (event === 'task.created') {
    const form = readStr(p, 'form_type');
    if (form) return `表单类型：${FORM_TYPE_LABELS[form] ?? form}`;
  }
  if (event === 'human.requested' || event === 'human.resolved') {
    const rawKey = readStr(p, 'field_key');
    const label = readStr(p, 'field_label') ?? (rawKey ? displayFieldLabel(rawKey) : null);
    const required = p.required === true ? '必填' : null;
    if (label) return [label, required, readStr(p, 'remember_scope')].filter(Boolean).join(' · ');
  }
  if (event === 'submission.unknown') {
    return `状态 ${readStr(p, 'status') ?? 'unknown'} · 已进入待核验，不会自动重提`;
  }
  if (event === 'submission.verified') {
    const receipt = readStr(p, 'receipt_id');
    return receipt ? `回执 ${receipt}` : `状态 ${readStr(p, 'status') ?? 'verified'}`;
  }
  if (event.startsWith('action.')) {
    const action = readStr(p, 'action_type') ?? readStr(p, 'tool') ?? readStr(p, 'field_key');
    const status = readStr(p, 'status');
    const parts = [action, status].filter(Boolean);
    if (parts.length) return parts.join(' · ');
  }
  if (event.startsWith('review.')) {
    const status = readStr(p, 'status');
    const reason = readStr(p, 'reason');
    if (status || reason) return [status, reason].filter(Boolean).join(' · ');
  }
  if (event.startsWith('submission.')) {
    const status = readStr(p, 'status');
    if (status) return `状态 ${status}`;
  }
  const keys = Object.keys(p);
  if (keys.length === 0) return '—';
  const preview = keys
    .slice(0, 3)
    .map((k) => {
      const v = p[k];
      const s = typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean' ? String(v) : '';
      return s ? `${k}=${s}` : k;
    })
    .join(' · ');
  return preview;
}

export function taskAttentionReason(state: TaskState): string | null {
  switch (state) {
    case 'waiting_human':
      return '需要你补充信息';
    case 'review':
      return '等待你审核确认';
    case 'paused':
      return '任务已暂停，等待继续';
    case 'verifying':
      return '提交结果待核验';
    case 'failed':
      return '执行失败，等待处理';
    default:
      return null;
  }
}

export function isTerminalState(state: TaskState): boolean {
  return state === 'succeeded' || state === 'failed' || state === 'cancelled';
}
