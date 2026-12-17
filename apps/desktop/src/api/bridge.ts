import type { ApiResult, ApplyAgentBridge, ErrorDetail } from '../../shared/protocol';

export class ApiClientError extends Error {
  public readonly status: number;
  public readonly detail: ErrorDetail;

  constructor(status: number, detail: ErrorDetail) {
    super(detail.message);
    this.name = 'ApiClientError';
    this.status = status;
    this.detail = detail;
  }
}

export function isBridgeAvailable(): boolean {
  const candidate = (window as unknown as { applyAgent?: unknown }).applyAgent;
  return typeof candidate === 'object' && candidate !== null;
}

export function getBridge(): ApplyAgentBridge {
  const bridge = (window as unknown as { applyAgent?: ApplyAgentBridge }).applyAgent;
  if (!bridge) {
    throw new Error('桌面桥不可用：请通过 Electron 桌面应用启动 ApplyAgent');
  }
  return bridge;
}

export function unwrap<T>(result: ApiResult<T>): T {
  if (result.ok) return result.data;
  throw new ApiClientError(result.status, result.error);
}

export async function call<T>(fn: (bridge: ApplyAgentBridge) => Promise<ApiResult<T>>): Promise<T> {
  return unwrap(await fn(getBridge()));
}

const ERROR_CODE_MESSAGES: Record<string, string> = {
  AUTH_REQUIRED: '本地服务会话已失效，请重启桌面应用。',
  POLICY_DENIED: '操作被本地安全策略拒绝（域名、来源或权限校验未通过）。',
  VERSION_CONFLICT: '这条内容刚在别处被更新，请刷新查看最新内容后再试。',
  STATE_CONFLICT: '当前任务状态不允许该操作，已为你刷新最新状态。',
  DUPLICATE_APPLICATION: '检测到可能重复投递，请确认后决定是否继续。',
  REVIEW_STALE: '提交前确认已失效，请重新核对最新内容后再确认。',
  IDEMPOTENCY_CONFLICT: '这次提交与之前的内容不一致，请重新提交。',
  MEMORY_CONFLICT: '这条信息之前保存过不同的内容，请选择使用新内容或保留旧内容。',
  RESOURCE_NOT_FOUND: '目标资源不存在或已被删除。',
  VALIDATION_ERROR: '输入内容不符合要求，请检查后重试。',
  INVALID_URL: '链接不合法，或指向不允许的本地/内网地址。',
  INVALID_INPUT: '输入不合法，请检查后重试。',
  FILE_TOO_LARGE: '文件超过大小限制。',
  UNSUPPORTED_FILE: '文件类型不受支持。',
  MODEL_NOT_CONFIGURED: '尚未启用 AI 模型，请先到「模型设置」启用云端 API 并填写 API Key。',
  MODEL_REQUEST_FAILED: 'AI 模型请求失败，请检查网络、API Key 或稍后重试。',
  MODEL_INVALID_OUTPUT: 'AI 模型返回内容异常，请稍后重试。',
  NETWORK_ERROR: '无法连接本地服务，请确认桌面应用后端仍在运行。',
  TIMEOUT: '请求本地服务超时，请稍后重试。',
  BRIDGE_ERROR: '本地桥接调用失败，请重试。',
};

export function describeApiError(error: unknown): string {
  if (error instanceof ApiClientError) {
    const mapped = ERROR_CODE_MESSAGES[error.detail.code];
    if (mapped) return mapped;
    return error.detail.message || '操作失败';
  }
  if (error instanceof Error && error.message) return error.message;
  return '操作失败，请重试。';
}

export function apiErrorCode(error: unknown): string | null {
  return error instanceof ApiClientError ? error.detail.code : null;
}
