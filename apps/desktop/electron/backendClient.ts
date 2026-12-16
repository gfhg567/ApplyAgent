/**
 * Main-process HTTP client for the local FastAPI backend.
 *
 * The per-startup session token lives only in this process; renderer never sees it.
 * Uses Node's global fetch (undici) which does not honor HTTP_PROXY for loopback calls.
 */

import type { ApiResult, ErrorDetail } from '../shared/protocol';

export interface BackendRequestOptions {
  query?: Record<string, unknown>;
  body?: unknown;
  idempotencyKey?: string;
  formData?: FormData;
  timeoutMs?: number;
}

function buildQuery(query: Record<string, unknown> | undefined): string {
  if (!query) return '';
  const usp = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue;
    usp.set(key, String(value));
  }
  const qs = usp.toString();
  return qs ? `?${qs}` : '';
}

function defaultError(status: number): ErrorDetail {
  return {
    code: status > 0 ? `HTTP_${status}` : 'NETWORK_ERROR',
    message: status > 0 ? `本地服务返回 HTTP ${status}` : '无法连接本地服务',
    retryable: status === 0 || status >= 500,
    trace_id: 'bridge',
  };
}

export function extractErrorDetail(parsed: unknown, status: number): ErrorDetail {
  if (typeof parsed === 'object' && parsed !== null && 'error' in parsed) {
    const err = (parsed as { error?: unknown }).error;
    if (typeof err === 'object' && err !== null) {
      const rec = err as Record<string, unknown>;
      if (typeof rec.code === 'string' && typeof rec.message === 'string') {
        return {
          code: rec.code,
          message: rec.message,
          retryable: rec.retryable === true,
          trace_id: typeof rec.trace_id === 'string' ? rec.trace_id : 'bridge',
          ...(typeof rec.details === 'object' && rec.details !== null
            ? { details: rec.details as Record<string, unknown> }
            : {}),
        };
      }
    }
  }
  return defaultError(status);
}

export class BackendClient {
  private readonly baseUrl: string;
  private readonly token: string;

  constructor(baseUrl: string, token: string) {
    this.baseUrl = baseUrl;
    this.token = token;
  }

  async request<T>(method: string, path: string, opts: BackendRequestOptions = {}): Promise<ApiResult<T>> {
    const url = `${this.baseUrl}${path}${buildQuery(opts.query)}`;
    const headers: Record<string, string> = { Authorization: `Bearer ${this.token}` };
    if (opts.idempotencyKey) headers['Idempotency-Key'] = opts.idempotencyKey;

    let body: RequestInit['body'];
    if (opts.formData) {
      body = opts.formData;
    } else if (opts.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(opts.body);
    }

    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), opts.timeoutMs ?? 20000);
    try {
      const res = await fetch(url, { method, headers, body, signal: controller.signal });
      const text = await res.text();
      let parsed: unknown = null;
      if (text) {
        try {
          parsed = JSON.parse(text);
        } catch {
          parsed = null;
        }
      }
      if (res.ok) {
        return { ok: true, status: res.status, data: parsed as T };
      }
      return { ok: false, status: res.status, error: extractErrorDetail(parsed, res.status) };
    } catch (exc) {
      const name = (exc as { name?: string } | null)?.name;
      const aborted = name === 'AbortError' || name === 'TimeoutError';
      return {
        ok: false,
        status: 0,
        error: {
          code: aborted ? 'TIMEOUT' : 'NETWORK_ERROR',
          message: aborted ? '请求本地服务超时' : '无法连接本地服务',
          retryable: true,
          trace_id: 'bridge',
        },
      };
    } finally {
      clearTimeout(timeout);
    }
  }

  /** Opens a streaming GET; caller owns AbortSignal and response body parsing. */
  async openStream(
    path: string,
    opts: {
      query?: Record<string, unknown>;
      headers?: Record<string, string>;
      signal: AbortSignal;
    },
  ): Promise<Response> {
    const url = `${this.baseUrl}${path}${buildQuery(opts.query)}`;
    const headers: Record<string, string> = {
      Authorization: `Bearer ${this.token}`,
      Accept: 'text/event-stream',
      ...(opts.headers ?? {}),
    };
    return fetch(url, { method: 'GET', headers, signal: opts.signal });
  }
}
