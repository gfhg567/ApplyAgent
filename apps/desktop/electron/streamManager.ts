/**
 * Main-process SSE subscription manager (ADR-009).
 *
 * Owns authenticated SSE connections with the local backend, reconnects using
 * `Last-Event-ID`, drops already-delivered event ids, and forwards sanitized frames
 * to the renderer over whitelisted IPC channels.
 */

import type {
  StreamStatus,
  StreamStatusEvent,
  TaskEventFrame,
} from '../shared/protocol';
import { parseSseChunk, type ParsedSseFrame } from '../shared/sse';

export interface StreamClient {
  openStream(
    path: string,
    opts: {
      query?: Record<string, unknown>;
      headers?: Record<string, string>;
      signal: AbortSignal;
    },
  ): Promise<Response>;
}

export interface TaskEventStreamManagerOptions {
  client: StreamClient;
  onFrame: (subscriptionId: string, frame: TaskEventFrame) => void;
  onStatus: (status: StreamStatusEvent) => void;
  /** Optional terminal-state probe so streams of finished tasks close instead of polling forever. */
  probeTerminalState?: (taskId: string) => Promise<boolean>;
  reconnectBaseMs?: number;
  reconnectMaxMs?: number;
  idleTimeoutS?: number;
}

interface Subscription {
  taskId: string;
  subscriptionId: string;
  lastEventId: number;
  controller: AbortController;
  timer: NodeJS.Timeout | null;
  wake: (() => void) | null;
  closed: boolean;
  finished: boolean;
}

function normalizeFrame(frame: ParsedSseFrame): TaskEventFrame | null {
  if (typeof frame.event !== 'string' || frame.event.length === 0) return null;
  const data = frame.data;
  if (typeof data !== 'object' || data === null || Array.isArray(data)) return null;
  const rec = data as Record<string, unknown>;
  if (typeof rec.task_id !== 'string') return null;
  if (typeof rec.revision !== 'number' || !Number.isInteger(rec.revision)) return null;
  if (typeof rec.timestamp !== 'string') return null;
  if (typeof rec.payload !== 'object' || rec.payload === null || Array.isArray(rec.payload)) {
    return null;
  }
  return {
    id: frame.id,
    event: frame.event,
    data: {
      task_id: rec.task_id,
      revision: rec.revision,
      timestamp: rec.timestamp,
      payload: rec.payload as Record<string, unknown>,
    },
  };
}

function errorMessage(exc: unknown): string {
  if (exc instanceof Error) return exc.message;
  return '事件流连接异常';
}

/**
 * Pure frame filter used by the manager and unit tests: keeps only frames newer
 * than the cursor and valid for the task event wire format.
 */
export function selectNewTaskFrames(
  frames: ParsedSseFrame[],
  lastEventId: number,
): { frames: TaskEventFrame[]; lastEventId: number } {
  const accepted: TaskEventFrame[] = [];
  let cursor = lastEventId;
  for (const raw of frames) {
    if (raw.id <= cursor) continue;
    const normalized = normalizeFrame(raw);
    if (!normalized) continue;
    cursor = raw.id;
    accepted.push(normalized);
  }
  return { frames: accepted, lastEventId: cursor };
}

export class TaskEventStreamManager {
  private readonly options: TaskEventStreamManagerOptions;
  private readonly subs = new Map<string, Subscription>();
  private readonly reconnectBaseMs: number;
  private readonly reconnectMaxMs: number;
  private readonly idleTimeoutS: number;

  constructor(options: TaskEventStreamManagerOptions) {
    this.options = options;
    this.reconnectBaseMs = options.reconnectBaseMs ?? 400;
    this.reconnectMaxMs = options.reconnectMaxMs ?? 3000;
    this.idleTimeoutS = options.idleTimeoutS ?? 20;
  }

  get activeSubscriptionIds(): string[] {
    return [...this.subs.keys()];
  }

  subscribe(taskId: string, subscriptionId: string, lastEventId: number | null): void {
    const existing = this.subs.get(subscriptionId);
    if (existing) {
      this.teardown(existing);
      this.subs.delete(subscriptionId);
    }
    const sub: Subscription = {
      taskId,
      subscriptionId,
      lastEventId: lastEventId ?? 0,
      controller: new AbortController(),
      timer: null,
      wake: null,
      closed: false,
      finished: false,
    };
    this.subs.set(subscriptionId, sub);
    void this.run(sub);
  }

  unsubscribe(subscriptionId: string): void {
    const sub = this.subs.get(subscriptionId);
    if (!sub) return;
    this.subs.delete(subscriptionId);
    this.teardown(sub);
  }

  closeAll(): void {
    for (const id of [...this.subs.keys()]) {
      this.unsubscribe(id);
    }
  }

  private teardown(sub: Subscription): void {
    sub.closed = true;
    if (sub.timer) {
      clearTimeout(sub.timer);
      sub.timer = null;
    }
    if (sub.wake) {
      const wake = sub.wake;
      sub.wake = null;
      wake();
    }
    try {
      sub.controller.abort();
    } catch {
      // already aborted
    }
  }

  private emitStatus(
    sub: Subscription,
    status: StreamStatus,
    message?: string,
    retryInMs?: number,
  ): void {
    if (sub.closed) return;
    const event: StreamStatusEvent = {
      subscriptionId: sub.subscriptionId,
      status,
      lastEventId: sub.lastEventId,
      ...(message ? { message } : {}),
      ...(retryInMs !== undefined ? { retryInMs } : {}),
    };
    this.options.onStatus(event);
  }

  private finish(sub: Subscription): void {
    if (sub.finished) return;
    sub.finished = true;
    this.subs.delete(sub.subscriptionId);
    sub.closed = true;
    this.options.onStatus({
      subscriptionId: sub.subscriptionId,
      status: 'closed',
      lastEventId: sub.lastEventId,
    });
  }

  private sleep(sub: Subscription, ms: number): Promise<void> {
    if (sub.closed) return Promise.resolve();
    return new Promise<void>((resolve) => {
      const done = () => {
        sub.wake = null;
        resolve();
      };
      sub.wake = done;
      sub.timer = setTimeout(() => {
        sub.timer = null;
        done();
      }, ms);
    });
  }

  private backoff(attempt: number): number {
    const exp = Math.min(attempt - 1, 4);
    return Math.min(this.reconnectMaxMs, this.reconnectBaseMs * 2 ** Math.max(0, exp));
  }

  private async run(sub: Subscription): Promise<void> {
    let attempt = 0;
    let firstAttempt = true;
    while (!sub.closed) {
      this.emitStatus(sub, firstAttempt ? 'connecting' : 'reconnecting');
      firstAttempt = false;
      const connectedAt = Date.now();
      let framesReceived = 0;

      try {
        const headers: Record<string, string> = {};
        if (sub.lastEventId > 0) {
          headers['Last-Event-ID'] = String(sub.lastEventId);
        }
        const res = await this.options.client.openStream(
          `/api/v1/tasks/${encodeURIComponent(sub.taskId)}/events`,
          {
            query: { follow: 'true', idle_timeout_s: String(this.idleTimeoutS) },
            headers,
            signal: sub.controller.signal,
          },
        );

        if (!res.ok) {
          let message = `本地事件流返回 HTTP ${res.status}`;
          try {
            const body = (await res.json()) as { error?: { message?: string } };
            if (body?.error?.message) message = String(body.error.message);
          } catch {
            // keep generic message
          }
          if ([400, 401, 403, 404].includes(res.status)) {
            this.emitStatus(sub, 'error', message);
            this.finishQuiet(sub);
            return;
          }
          attempt += 1;
          const delay = this.backoff(attempt);
          this.emitStatus(sub, 'reconnecting', message, delay);
          await this.sleep(sub, delay);
          continue;
        }

        attempt = 0;
        this.emitStatus(sub, 'connected');

        const body = res.body;
        if (!body) {
          const delay = this.backoff(1);
          this.emitStatus(sub, 'reconnecting', '事件流响应为空', delay);
          await this.sleep(sub, delay);
          continue;
        }

        const reader = body.getReader();
        const decoder = new TextDecoder('utf-8');
        let buffer = '';
        while (!sub.closed) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const parsed = parseSseChunk(buffer, '');
          buffer = parsed.rest;
          const selected = selectNewTaskFrames(parsed.frames, sub.lastEventId);
          sub.lastEventId = selected.lastEventId;
          for (const frame of selected.frames) {
            framesReceived += 1;
            if (sub.closed) break;
            this.options.onFrame(sub.subscriptionId, frame);
          }
        }
        try {
          await reader.cancel();
        } catch {
          // stream already closed
        }
        if (sub.closed) return;

        // Stream ended: either the task reached a terminal state or the idle timeout elapsed.
        const elapsed = Date.now() - connectedAt;
        if (framesReceived === 0 && elapsed < 1500 && this.options.probeTerminalState) {
          try {
            if (await this.options.probeTerminalState(sub.taskId)) {
              this.finish(sub);
              return;
            }
          } catch {
            // probe failure: fall through to reconnect
          }
        }
        if (sub.closed) return;
        const delay = this.reconnectBaseMs;
        this.emitStatus(sub, 'reconnecting', undefined, delay);
        await this.sleep(sub, delay);
      } catch (exc) {
        if (sub.closed) return;
        attempt += 1;
        const delay = this.backoff(attempt);
        this.emitStatus(sub, 'reconnecting', errorMessage(exc), delay);
        await this.sleep(sub, delay);
      }
    }
  }

  private finishQuiet(sub: Subscription): void {
    if (sub.finished) return;
    sub.finished = true;
    sub.closed = true;
    this.subs.delete(sub.subscriptionId);
  }
}
