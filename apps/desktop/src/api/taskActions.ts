import type { ApiResult, ApplyAgentBridge } from '../../shared/protocol';

export type TaskControlAction = 'start' | 'pause' | 'resume' | 'cancel' | 'retry' | 'verify';

export const TASK_ACTION_SUCCESS_MESSAGES: Record<TaskControlAction, string> = {
  start: '已领取任务，Agent 开始执行',
  pause: '已请求暂停，将在安全动作边界生效',
  resume: '已继续执行任务',
  cancel: '已提交取消请求',
  retry: '任务已重新排队',
  verify: '已触发只读核验（不会重复提交）',
};

export async function performTaskAction(
  bridge: ApplyAgentBridge,
  action: TaskControlAction,
  taskId: string,
  expectedRevision: number,
): Promise<ApiResult<unknown>> {
  const input = { expected_revision: expectedRevision };
  switch (action) {
    case 'start':
      return bridge.startTask(taskId, input);
    case 'pause':
      return bridge.pauseTask(taskId, input);
    case 'resume':
      return bridge.resumeTask(taskId, input);
    case 'cancel':
      return bridge.cancelTask(taskId, input);
    case 'retry':
      return bridge.retryTask(taskId, input);
    case 'verify':
      return bridge.verifyTask(taskId, input);
  }
}
