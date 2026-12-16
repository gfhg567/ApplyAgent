import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { StreamStatusEvent, TaskEventFrame } from '../shared/protocol';
import {
  getTaskStreamSnapshot,
  mergeTaskEventFrame,
  resetTaskStreamStoreForTests,
  subscribeTaskStream,
  useTaskStream,
} from '../src/state/taskStreamStore';

function frame(id: number): TaskEventFrame {
  return {
    id,
    event: 'task.state_changed',
    data: {
      task_id: 'task-1',
      revision: id,
      timestamp: '2026-12-16T10:00:00+00:00',
      payload: { from_state: 'queued', to_state: 'running' },
    },
  };
}

interface FakeBridgeState {
  startCalls: Array<{ taskId: string; subscriptionId: string; lastEventId: number | null }>;
  stopCalls: string[];
  onFrame?: (frame: TaskEventFrame) => void;
  onStatus?: (status: StreamStatusEvent) => void;
}

function installFakeBridge(): FakeBridgeState {
  const state: FakeBridgeState = { startCalls: [], stopCalls: [] };
  const fake = {
    startTaskEvents: vi.fn(
      async (
        taskId: string,
        subscriptionId: string,
        lastEventId: number | null,
        onFrame: (frame: TaskEventFrame) => void,
        onStatus: (status: StreamStatusEvent) => void,
      ) => {
        state.startCalls.push({ taskId, subscriptionId, lastEventId });
        state.onFrame = onFrame;
        state.onStatus = onStatus;
        return { ok: true, status: 200, data: { subscriptionId } };
      },
    ),
    stopTaskEvents: vi.fn((subscriptionId: string) => {
      state.stopCalls.push(subscriptionId);
    }),
  };
  Object.defineProperty(window, 'applyAgent', { value: fake, configurable: true, writable: true });
  return state;
}

describe('mergeTaskEventFrame', () => {
  it('deduplicates by event id and ignores stale replay frames at or below the cursor', () => {
    const a = mergeTaskEventFrame([], 0, frame(1));
    const b = mergeTaskEventFrame(a.events, a.lastEventId, frame(2));
    const dup = mergeTaskEventFrame(b.events, b.lastEventId, frame(2));
    const stale = mergeTaskEventFrame(b.events, b.lastEventId, frame(1));
    expect(b.events.map((e) => e.id)).toEqual([1, 2]);
    expect(b.lastEventId).toBe(2);
    expect(dup.changed).toBe(false);
    expect(stale.changed).toBe(false);
    expect(stale.events.map((e) => e.id)).toEqual([1, 2]);
  });
});

describe('taskStreamStore', () => {
  beforeEach(() => {
    resetTaskStreamStoreForTests();
    installFakeBridge();
  });

  it('shares one bridge subscription across subscribers and dedups replayed events', async () => {
    const bridge = installFakeBridge();
    const l1 = vi.fn();
    const l2 = vi.fn();
    const unsub1 = subscribeTaskStream('task-1', l1);
    const unsub2 = subscribeTaskStream('task-1', l2);
    expect(bridge.startCalls).toHaveLength(1);
    expect(bridge.startCalls[0]).toMatchObject({ taskId: 'task-1', lastEventId: null });

    bridge.onStatus?.({ subscriptionId: bridge.startCalls[0].subscriptionId, status: 'connected', lastEventId: 0 });
    bridge.onFrame?.(frame(1));
    bridge.onFrame?.(frame(1));
    bridge.onFrame?.(frame(2));
    bridge.onStatus?.({
      subscriptionId: bridge.startCalls[0].subscriptionId,
      status: 'reconnecting',
      lastEventId: 2,
      message: 'connection reset',
    });

    const snapshot = getTaskStreamSnapshot('task-1');
    expect(snapshot.events.map((e) => e.id)).toEqual([1, 2]);
    expect(snapshot.lastEventId).toBe(2);
    expect(snapshot.status).toBe('reconnecting');
    expect(snapshot.reconnects).toBe(1);
    expect(snapshot.subscribed).toBe(true);
    expect(l1).toHaveBeenCalled();
    expect(l2).toHaveBeenCalled();

    unsub1();
    expect(bridge.stopCalls).toHaveLength(0);
    unsub2();
    expect(bridge.stopCalls).toHaveLength(1);
  });

  it('resumes from the cached lastEventId when resubscribing the same task', async () => {
    const bridge = installFakeBridge();
    const unsub = subscribeTaskStream('task-2', () => undefined);
    const subId = bridge.startCalls[0].subscriptionId;
    bridge.onStatus?.({ subscriptionId: subId, status: 'connected', lastEventId: 0 });
    bridge.onFrame?.({ ...frame(3), data: { ...frame(3).data, task_id: 'task-2' } });
    unsub();

    const unsub2 = subscribeTaskStream('task-2', () => undefined);
    expect(bridge.startCalls).toHaveLength(2);
    expect(bridge.startCalls[1].lastEventId).toBe(3);
    const newSubId = bridge.startCalls[1].subscriptionId;
    bridge.onStatus?.({ subscriptionId: newSubId, status: 'connected', lastEventId: 3 });
    bridge.onFrame?.({ ...frame(3), data: { ...frame(3).data, task_id: 'task-2' } });
    bridge.onFrame?.({ ...frame(4), data: { ...frame(4).data, task_id: 'task-2' } });
    expect(getTaskStreamSnapshot('task-2').events.map((e) => e.id)).toEqual([3, 4]);
    expect(getTaskStreamSnapshot('task-2').lastEventId).toBe(4);
    unsub2();
  });

  it('returns a stable empty snapshot when no task is selected', () => {
    const s1 = getTaskStreamSnapshot('missing');
    const s2 = getTaskStreamSnapshot('missing');
    expect(s1).toBe(s2);
    expect(s1.events).toEqual([]);
    expect(typeof useTaskStream).toBe('function');
  });
});
