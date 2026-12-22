/**
 * Background desktop notification watcher for ALL concurrent company tasks.
 *
 * Polls the local backend over loopback (using the main-process session token) and
 * fires a native OS bottom-right toast whenever ANY task — foreground or background —
 * needs user attention (missing info, login, captcha, manual control, failure, or
 * ready for manual review/submit). Clicking the toast focuses ApplyAgent on that task.
 */

import type {
  ApiResult,
  HumanRequest,
  Job,
  Paginated,
  TaskSummary,
} from '../shared/protocol';

export interface NotificationClient {
  request<T>(method: 'GET', path: string): Promise<ApiResult<T>>;
}

export interface DesktopAlertPayload {
  taskId: string;
  title: string;
  body: string;
  severity: 'attention' | 'error' | 'ready';
}

export interface TaskNotifierOptions {
  client: NotificationClient;
  showNotification: (payload: DesktopAlertPayload) => void;
  pollIntervalMs?: number;
}

function compact(text: string | null | undefined, maxLen = 90): string {
  const cleaned = String(text ?? '').replace(/\s+/g, ' ').trim();
  if (!cleaned) return '';
  return cleaned.length > maxLen ? `${cleaned.slice(0, maxLen - 1)}…` : cleaned;
}

export class TaskAttentionNotifier {
  private readonly client: NotificationClient;
  private readonly showNotification: (payload: DesktopAlertPayload) => void;
  private readonly pollIntervalMs: number;
  private timer: ReturnType<typeof setInterval> | null = null;
  private running = false;
  private polling = false;
  private seeded = false;
  private readonly notifiedKeys = new Set<string>();
  private readonly jobs = new Map<string, { company: string; title: string }>();

  constructor(options: TaskNotifierOptions) {
    this.client = options.client;
    this.showNotification = options.showNotification;
    this.pollIntervalMs = options.pollIntervalMs ?? 2500;
  }

  start(): void {
    if (this.running) return;
    this.running = true;
    void this.seedAndPoll();
    this.timer = setInterval(() => {
      void this.pollOnce();
    }, this.pollIntervalMs);
  }

  stop(): void {
    this.running = false;
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }

  /** Trigger an immediate check when the foreground SSE stream reports an attention event. */
  triggerImmediateCheck(): void {
    if (!this.running || !this.seeded) return;
    void this.pollOnce();
  }

  private async refreshJobsIfNeeded(jobRefs: string[]): Promise<void> {
    const missing = jobRefs.some((ref) => ref && !this.jobs.has(ref));
    if (!missing && this.jobs.size > 0) return;
    try {
      const res = await this.client.request<Paginated<Job>>('GET', '/api/v1/jobs?limit=200');
      if (!res.ok) return;
      for (const job of res.data.items ?? []) {
        this.jobs.set(job.id, {
          company: compact(job.company_name, 40) || '投递任务',
          title: compact(job.title, 50) || job.id,
        });
      }
    } catch {
      // best-effort label lookup
    }
  }

  private jobLabel(jobRef: string): { company: string; title: string } {
    return this.jobs.get(jobRef) ?? { company: '投递任务', title: compact(jobRef, 40) };
  }

  private async seedAndPoll(): Promise<void> {
    await this.pollInternal(true);
    this.seeded = true;
  }

  async pollOnce(): Promise<void> {
    if (!this.seeded) {
      await this.seedAndPoll();
      return;
    }
    await this.pollInternal(false);
  }

  private async pollInternal(seedOnly: boolean): Promise<void> {
    if (this.polling) return;
    this.polling = true;
    try {
      const res = await this.client.request<Paginated<TaskSummary>>('GET', '/api/v1/tasks?limit=50');
      if (!res.ok) return;
      const tasks = res.data.items ?? [];
      const interesting = tasks.filter(
        (t) => t.state === 'waiting_human' || t.state === 'failed' || t.state === 'review',
      );
      if (interesting.length === 0) return;

      if (!seedOnly) {
        await this.refreshJobsIfNeeded(interesting.map((t) => t.job_ref));
      }

      for (const task of interesting) {
        if (task.state === 'waiting_human') {
          await this.handleWaitingTask(task, seedOnly);
        } else if (task.state === 'failed') {
          const key = `failed:${task.task_id}:${task.revision}:${task.error_code ?? ''}`;
          if (this.notifiedKeys.has(key)) continue;
          this.notifiedKeys.add(key);
          if (seedOnly) continue;
          const { company, title } = this.jobLabel(task.job_ref);
          const codePart = task.error_code ? `（${task.error_code}）` : '';
          this.showNotification({
            taskId: task.task_id,
            title: `【${company}】投递遇到问题`,
            body: `${title} 已暂停${codePart}，点击查看原因并处理`,
            severity: 'error',
          });
        } else if (task.state === 'review') {
          const key = `review:${task.task_id}:${task.revision}`;
          if (this.notifiedKeys.has(key)) continue;
          this.notifiedKeys.add(key);
          if (seedOnly) continue;
          const { company, title } = this.jobLabel(task.job_ref);
          this.showNotification({
            taskId: task.task_id,
            title: `【${company}】表单已填完，等你核对提交`,
            body: `${title} 已自动填写完成，请核对无误后手动提交`,
            severity: 'ready',
          });
        }
      }
    } catch {
      // network/backend hiccup: retry on next tick
    } finally {
      this.polling = false;
    }
  }

  private async handleWaitingTask(task: TaskSummary, seedOnly: boolean): Promise<void> {
    let pending: HumanRequest[] = [];
    try {
      const reqRes = await this.client.request<Paginated<HumanRequest>>(
        'GET',
        `/api/v1/tasks/${encodeURIComponent(task.task_id)}/requests?status=pending`,
      );
      if (reqRes.ok) {
        pending = reqRes.data.items ?? [];
      }
    } catch {
      pending = [];
    }

    const req = pending[0];
    const reqId = req?.request_id ?? '';
    const key = reqId
      ? `waiting:${task.task_id}:${reqId}`
      : `waiting:${task.task_id}:rev:${task.revision}`;
    if (this.notifiedKeys.has(key)) return;
    this.notifiedKeys.add(key);
    if (seedOnly) return;

    const { company, title } = this.jobLabel(task.job_ref);
    const interaction = req?.interaction ?? '';
    const question = compact(req?.question ?? '', 72);
    const fieldLabel = compact(req?.field_label || req?.field_key || '', 30);

    let notifTitle = `【${company}】需要你协助处理`;
    let notifBody = `${title}：${question || fieldLabel || '请打开页面或桌面端查看'}`;

    if (req?.kind === 'login') {
      notifTitle = `【${company}】需要你完成登录`;
      notifBody = `${title}：请在浏览器页面或右侧网申助手完成登录后点「我已完成」`;
    } else if (req?.kind === 'captcha') {
      notifTitle =
        interaction === 'sms_code'
          ? `【${company}】需要输入短信验证码`
          : `【${company}】需要完成安全验证`;
      notifBody =
        interaction === 'sms_code'
          ? `${title}：请查看手机短信并在右侧网申助手或桌面端提交验证码`
          : `${title}：请在浏览器页面完成图形/滑块验证后点击「我已完成」`;
    } else if (req?.kind === 'unsupported_control') {
      notifTitle = `【${company}】有控件需手动处理`;
      notifBody = `${title}：${question || fieldLabel || '请在浏览器页面手动操作后点击「我已完成」'}`;
    } else {
      notifTitle = `【${company}】需要你补充信息`;
      notifBody = `${title}：${question || (fieldLabel ? `请补充「${fieldLabel}」` : '请查看待补充项')}`;
    }

    this.showNotification({
      taskId: task.task_id,
      title: notifTitle,
      body: notifBody,
      severity: 'attention',
    });
  }
}
