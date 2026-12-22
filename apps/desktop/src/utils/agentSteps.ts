import type { AgentActivityStep, TaskEventFrame } from '../../shared/protocol';
import { fieldLabel } from './display';

const OP_LABELS: Record<string, string> = {
  navigate: '打开招聘页面',
  fill: '填写',
  select: '选择',
  upload: '上传',
  verify_field: '核对',
  observe: '查看页面',
  scroll: '滚动页面',
};

const CLICK_INTENT_LABELS: Record<string, string> = {
  next_step: '下一步',
  prev_step: '上一步',
  open_dropdown: '下拉选项',
  add_entry: '添加经历条目',
  remove_entry: '删除空白条目',
  expand_section: '展开更多',
  save_draft: '保存草稿',
  navigate_tab: '切换标签',
  toggle_checkbox: '勾选同意项',
  select_radio: '单选项',
  review_form: '审核/预览页',
};

const REVIEW_REASON_LABELS: Record<string, string> = {
  superseded_by_new_review: '页面内容有更新，需要重新确认',
  expired: '确认已超时，需要重新确认',
  requeued_for_review: '任务返回后需要重新确认',
  digest_changed: '页面内容发生变化，需要重新确认',
};

function str(payload: Record<string, unknown>, key: string): string {
  const value = payload[key];
  return typeof value === 'string' ? value : '';
}

function fieldLabelFromKey(actionKey: string): string {
  const rawWithSuffix = actionKey.includes(':')
    ? actionKey.slice(actionKey.indexOf(':') + 1)
    : actionKey;
  const raw = rawWithSuffix.split('#')[0];
  const parts = raw.split(':').filter(Boolean);
  const candidate = parts.length > 0 ? parts[parts.length - 1] : raw;
  return fieldLabel(candidate);
}

function describeAction(payload: Record<string, unknown>): { text: string; tone: string } {
  const status = str(payload, 'status');
  const actionKey = str(payload, 'action_key');
  const operation = str(payload, 'operation');
  const intent = status === 'intent' || !status;
  const verified = status === 'verified' || status === 'ok';
  const denied = status === 'denied';
  const failed = status === 'failed' || status === 'unknown' || denied;

  if (operation === 'ai_option') {
    const label = str(payload, 'field_label') || fieldLabelFromKey(actionKey) || '字段';
    const chosen = str(payload, 'chosen');
    const reason = str(payload, 'reason');
    let text = chosen ? `AI 分析选项：${label} → ${chosen}` : `AI 分析字段：${label}`;
    if (reason) text = `${text}（${reason}）`;
    return { text: text.slice(0, 160), tone: 'key' };
  }
  if (operation === 'ai_fill') {
    const label = str(payload, 'field_label') || fieldLabelFromKey(actionKey) || '字段';
    const reason = str(payload, 'reason');
    let text = `AI 智能填写：${label}`;
    if (reason) text = `${text}（${reason}）`;
    return { text: text.slice(0, 160), tone: 'key' };
  }
  if (operation === 'ai_question') {
    const label = str(payload, 'field_label') || fieldLabelFromKey(actionKey) || '字段';
    return { text: `AI 正在组织追问：${label}`, tone: 'key' };
  }
  if (operation === 'ai_audit_fix') {
    const label = str(payload, 'field_label') || fieldLabelFromKey(actionKey) || '字段';
    const reason = str(payload, 'reason');
    const text = `AI 复核修正：${label}${reason ? `（${reason}）` : ''}`;
    return { text: text.slice(0, 160), tone: 'warn' };
  }
  if (operation === 'ai_audit_ok') {
    const summary = str(payload, 'summary') || '整页已填项';
    return { text: `AI 全页复核通过（${summary}）`, tone: 'ok' };
  }
  if (operation === 'ai_memory') {
    const summary = str(payload, 'summary') || '已记住你的补充经历与偏好';
    return { text: `已永久记住：${summary}`.slice(0, 160), tone: 'ok' };
  }
  if (operation === 'verify') {
    const summary = str(payload, 'summary') || '已打开原岗位页面供你核对投递状态';
    return { text: summary.slice(0, 160), tone: failed ? 'err' : 'ok' };
  }
  if (operation === 'navigate') {
    if (intent) return { text: '正在打开招聘页面', tone: '' };
    if (verified) return { text: '已打开招聘页面', tone: 'ok' };
    return { text: '打开招聘页面未成功', tone: 'err' };
  }
  if (operation === 'click') {
    const parts = actionKey.split(':');
    const intentKey = parts.length > 1 ? parts[1] : '';
    const label = CLICK_INTENT_LABELS[intentKey] ?? '页面按钮';
    if (intent) return { text: `正在点击「${label}」`, tone: '' };
    if (verified) return { text: `已点击「${label}」`, tone: 'ok' };
    return { text: `点击「${label}」未成功`, tone: 'err' };
  }
  if (operation === 'observe') {
    return { text: '正在查看页面', tone: '' };
  }
  if (['fill', 'select', 'upload', 'verify_field'].includes(operation)) {
    const label = fieldLabelFromKey(actionKey) || '字段';
    const verb = OP_LABELS[operation] ?? '操作';
    if (intent) return { text: `正在${verb} ${label}`, tone: '' };
    if (verified) return { text: `已${verb} ${label}`, tone: 'ok' };
    if (denied) return { text: `${verb} ${label} 被安全策略拦截`, tone: 'err' };
    if (failed) return { text: `${verb} ${label} 未成功`, tone: 'err' };
    return { text: `${verb} ${label}`, tone: '' };
  }
  const summary = str(payload, 'summary');
  if (summary) {
    return { text: summary.slice(0, 160), tone: failed ? 'err' : 'ok' };
  }
  const verb = OP_LABELS[operation] ?? (operation || '执行操作');
  return intent ? { text: `正在${verb}`, tone: '' } : { text: `已${verb}`, tone: 'ok' };
}

export function describeAgentStep(frame: TaskEventFrame): AgentActivityStep {
  const event = frame.event;
  const payload = frame.data.payload ?? {};
  let text = event;
  let tone = '';

  if (event === 'task.created') {
    text = '任务已创建，准备自动投递';
    tone = 'key';
  } else if (event === 'task.state_changed') {
    const toState = str(payload, 'to_state');
    if (toState === 'running') {
      text = '开始自动查看并填写申请表单';
      tone = 'key';
    } else if (toState === 'waiting_human') {
      text = '需要你补充信息或人工处理';
      tone = 'warn';
    } else if (toState === 'review') {
      text = '表单已填写完成，等待你审核确认';
      tone = 'warn';
    } else if (toState === 'submitting') {
      text = '已获得你的授权，正在提交申请';
      tone = 'key';
    } else if (toState === 'verifying') {
      text = '提交结果待核验，不会自动重复提交';
      tone = 'warn';
    } else if (toState === 'succeeded') {
      text = '投递成功，提交结果已核验';
      tone = 'ok';
    } else if (toState === 'failed') {
      text = '任务执行失败';
      tone = 'err';
    } else if (toState === 'cancelled') {
      text = '任务已取消';
    } else if (toState === 'paused') {
      text = '任务已暂停';
      tone = 'warn';
    } else if (toState === 'queued') {
      text = '任务已进入队列，等待执行';
    } else {
      text = '任务状态已更新';
    }
  } else if (event.startsWith('action.')) {
    const described = describeAction(payload);
    text = described.text;
    tone = described.tone;
  } else if (event === 'human.requested') {
    const kind = str(payload, 'kind');
    if (kind === 'login') {
      text = '等待你本人在可见浏览器中登录网站';
    } else if (kind === 'captcha') {
      text = '等待你本人完成验证码';
    } else {
      const rawKey = str(payload, 'field_key');
      const label = str(payload, 'field_label') || (rawKey ? fieldLabel(rawKey) : '');
      text = `需要你补充：${label || '信息'}`;
    }
    tone = 'warn';
  } else if (event === 'human.resolved') {
    const rawKey = str(payload, 'field_key');
    const label = str(payload, 'field_label') || (rawKey ? fieldLabel(rawKey) : '');
    text = `已收到你填写的信息：${label || '信息'}`;
    tone = 'ok';
  } else if (event === 'review.ready') {
    text = '已生成提交前确认清单，等待你审核';
    tone = 'ok';
  } else if (event === 'review.invalidated') {
    text = REVIEW_REASON_LABELS[str(payload, 'reason')] ?? '提交前确认已更新，请重新确认';
    tone = 'warn';
  } else if (event === 'submission.unknown') {
    text = '提交结果暂时无法确认，已进入待核验';
    tone = 'warn';
  } else if (event === 'submission.verified') {
    const receipt = str(payload, 'receipt_id');
    text = receipt ? `提交成功，回执 ${receipt}` : '提交结果已核验';
    tone = 'ok';
  } else if (event === 'submission.intent') {
    text = '正在提交申请';
    tone = 'key';
  } else if (event === 'memory.updated') {
    text = '已更新 AI 记忆';
  }

  return {
    id: `evt-${frame.id}`,
    at: frame.data.timestamp,
    event,
    tone,
    text: text.slice(0, 240),
  };
}
