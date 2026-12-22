import { describe, expect, it } from 'vitest';
import {
  TaskAttentionNotifier,
  type DesktopAlertPayload,
  type NotificationClient,
} from '../electron/taskNotifier';
import type { ApiResult } from '../shared/protocol';

function ok<T>(data: T): ApiResult<T> {
  return { ok: true, status: 200, data };
}

describe('TaskAttentionNotifier (multi-company desktop bottom-right toasts)', () => {
  it('suppresses historical tasks on startup seed, then notifies on new waiting_human, review, and failed tasks without duplicates', async () => {
    const alerts: DesktopAlertPayload[] = [];
    let phase = 0;

    const client: NotificationClient = {
      async request<T>(_method: 'GET', path: string): Promise<ApiResult<T>> {
        if (path.startsWith('/api/v1/jobs')) {
          return ok({
            items: [
              { id: 'job-sany', company_name: '三一集团有限公司', title: 'Agent开发工程师' },
              { id: 'job-cmhk', company_name: '招商局集团', title: 'AI算法实习生' },
              { id: 'job-cmcc', company_name: '中国移动', title: '大模型研发实习生' },
            ],
            next_cursor: null,
          }) as ApiResult<T>;
        }
        if (path.startsWith('/api/v1/tasks?')) {
          if (phase === 0) {
            return ok({
              items: [
                { task_id: 't-old', job_ref: 'job-sany', state: 'waiting_human', revision: 2, error_code: null },
              ],
              next_cursor: null,
            }) as ApiResult<T>;
          }
          return ok({
            items: [
              { task_id: 't-old', job_ref: 'job-sany', state: 'waiting_human', revision: 2, error_code: null },
              { task_id: 't-cmhk', job_ref: 'job-cmhk', state: 'waiting_human', revision: 1, error_code: null },
              { task_id: 't-sany2', job_ref: 'job-sany', state: 'review', revision: 3, error_code: null },
              { task_id: 't-cmcc', job_ref: 'job-cmcc', state: 'failed', revision: 2, error_code: 'NAVIGATION_FAILED' },
            ],
            next_cursor: null,
          }) as ApiResult<T>;
        }
        if (path.includes('t-old/requests')) {
          return ok({
            items: [{ request_id: 'req-old', kind: 'missing_field', field_key: 'x', field_label: '旧问题', question: '旧问题' }],
            next_cursor: null,
          }) as ApiResult<T>;
        }
        if (path.includes('t-cmhk/requests')) {
          return ok({
            items: [
              {
                request_id: 'req-batch-1',
                kind: 'missing_field',
                field_key: 'page_batch:abc',
                field_label: '本页待补充（3项）',
                question: '本页其余字段已全部自动填完，还剩 3 项需要你确认',
              },
            ],
            next_cursor: null,
          }) as ApiResult<T>;
        }
        return ok({ items: [], next_cursor: null }) as ApiResult<T>;
      },
    };

    const notifier = new TaskAttentionNotifier({
      client,
      showNotification: (payload) => alerts.push(payload),
    });

    // Seed run: historical waiting task must NOT spam notification
    await notifier.pollOnce();
    expect(alerts).toHaveLength(0);

    // Phase 1: three concurrent companies hit waiting_human, review, and failed
    phase = 1;
    await notifier.pollOnce();
    expect(alerts).toHaveLength(3);
    expect(alerts.find((a) => a.taskId === 't-cmhk')?.title).toContain('招商局集团');
    expect(alerts.find((a) => a.taskId === 't-cmhk')?.title).toContain('补充信息');
    expect(alerts.find((a) => a.taskId === 't-cmhk')?.body).toContain('本页其余字段已全部自动填完');
    expect(alerts.find((a) => a.taskId === 't-sany2')?.title).toContain('表单已填完');
    expect(alerts.find((a) => a.taskId === 't-cmcc')?.title).toContain('中国移动');
    expect(alerts.find((a) => a.taskId === 't-cmcc')?.severity).toBe('error');

    // Re-polling same state must deduplicate (0 new notifications)
    await notifier.pollOnce();
    expect(alerts).toHaveLength(3);
  });
});
