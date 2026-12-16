// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { TaskEventStreamManager, type StreamClient } from '../electron/streamManager';
import type { StreamStatusEvent, TaskEventFrame } from '../shared/protocol';

function frameText(id: number, taskId = 'task-1'): string {
  return (
    `id: ${id}\n` +
    `event: task.state_changed\n` +
    `data: ${JSON.stringify({
      task_id: taskId,
      revision: id,
      timestamp: '2026-12-16T10:00:00+00:00',
      payload: { from_state: 'queued', to_state: 'running' },
    })}\n\n`
  );
}

function streamResponse(chunks: string[]): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

async function waitFor(predicate: () => boolean, timeoutMs = 2000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
  throw new Error('waitFor timeout');
}

describe('TaskEventStreamManager', () => {
  it('reconnects with Last-Event-ID and forwards each event id exactly once', async () => {
    const calls: Array<{ headers?: Record<string, string>; query?: Record<string, unknown> }> = [];
    let call = 0;
    const client: StreamClient = {
      async openStream(_path, opts) {
        calls.push({ headers: opts.headers, query: opts.query });
        call += 1;
        if (call === 1) {
          // Deliberately split event #2 across two chunks.
          const raw = frameText(1) + frameText(2);
          return streamResponse([raw.slice(0, raw.length - 12), raw.slice(raw.length - 12)]);
        }
        // Replay includes duplicate id 2 plus new id 3.
        return streamResponse([frameText(2) + frameText(3)]);
      },
    };
    const frames: TaskEventFrame[] = [];
    const statuses: StreamStatusEvent[] = [];
    const manager = new TaskEventStreamManager({
      client,
      reconnectBaseMs: 5,
      reconnectMaxMs: 10,
      onFrame: (_sub, frame) => frames.push(frame),
      onStatus: (status) => statuses.push(status),
    });

    manager.subscribe('task-1', 'sub-test-1', null);
    await waitFor(() => frames.length >= 3);
    manager.unsubscribe('sub-test-1');

    expect(frames.map((f) => f.id)).toEqual([1, 2, 3]);
    expect(calls.length).toBeGreaterThanOrEqual(2);
    expect(calls[0].headers?.['Last-Event-ID']).toBeUndefined();
    expect(calls[1].headers?.['Last-Event-ID']).toBe('2');
    expect(calls[0].query?.follow).toBe('true');
    expect(statuses.some((s) => s.status === 'connected')).toBe(true);
    expect(statuses.some((s) => s.status === 'reconnecting')).toBe(true);
    expect(manager.activeSubscriptionIds).toHaveLength(0);
  });

  it('stops retrying on non-retryable 404 and reports an error status', async () => {
    let calls = 0;
    const client: StreamClient = {
      async openStream() {
        calls += 1;
        return new Response(JSON.stringify({ error: { message: 'task not found' } }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        });
      },
    };
    const statuses: StreamStatusEvent[] = [];
    const manager = new TaskEventStreamManager({
      client,
      reconnectBaseMs: 5,
      reconnectMaxMs: 10,
      onFrame: () => undefined,
      onStatus: (s) => statuses.push(s),
    });
    manager.subscribe('task-missing', 'sub-test-2', null);
    await waitFor(() => statuses.some((s) => s.status === 'error'));
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(calls).toBe(1);
    expect(manager.activeSubscriptionIds).toHaveLength(0);
  });

  it('closes instead of polling forever when the task is terminal', async () => {
    let calls = 0;
    const client: StreamClient = {
      async openStream() {
        calls += 1;
        return streamResponse([]);
      },
    };
    const statuses: StreamStatusEvent[] = [];
    const manager = new TaskEventStreamManager({
      client,
      reconnectBaseMs: 5,
      reconnectMaxMs: 10,
      onFrame: () => undefined,
      onStatus: (s) => statuses.push(s),
      probeTerminalState: async () => true,
    });
    manager.subscribe('task-done', 'sub-test-3', 7);
    await waitFor(() => statuses.some((s) => s.status === 'closed'));
    expect(calls).toBe(1);
    expect(statuses[statuses.length - 1].lastEventId).toBe(7);
    expect(manager.activeSubscriptionIds).toHaveLength(0);
  });
});
