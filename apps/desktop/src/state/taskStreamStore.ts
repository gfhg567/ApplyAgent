import { useCallback, useSyncExternalStore } from 'react';
import type {
  StreamStatus,
  StreamStatusEvent,
  TaskEventFrame,
} from '../../shared/protocol';
import { getBridge } from '../api/bridge';

/**
 * Shared task-event stream store.
 *
 * Multiple components (task detail + right collaboration panel) can watch the same
 * task without opening duplicate SSE connections. Events are deduplicated and sorted
 * by event id, and the last delivered id is kept as the resume cursor.
 */

export interface TaskStreamSnapshot {
  taskId: string;
  events: TaskEventFrame[];
  lastEventId: number;
  status: StreamStatus;
  errorMessage: string | null;
  reconnects: number;
  subscribed: boolean;
}

export const EMPTY_TASK_STREAM: TaskStreamSnapshot = {
  taskId: '',
  events: [],
  lastEventId: 0,
  status: 'closed',
  errorMessage: null,
  reconnects: 0,
  subscribed: false,
};

interface StreamEntry {
  snapshot: TaskStreamSnapshot;
  listeners: Set<() => void>;
  subscriptionId: string | null;
  refCount: number;
  started: boolean;
}

const entries = new Map<string, StreamEntry>();
let subscriptionCounter = 0;

export function mergeTaskEventFrame(
  events: TaskEventFrame[],
  lastEventId: number,
  frame: TaskEventFrame,
): { events: TaskEventFrame[]; lastEventId: number; changed: boolean } {
  if (frame.id <= lastEventId) return { events, lastEventId, changed: false };
  if (events.some((e) => e.id === frame.id)) return { events, lastEventId, changed: false };
  const next = [...events, frame].sort((a, b) => a.id - b.id);
  return { events: next, lastEventId: frame.id, changed: true };
}

function makeSubscriptionId(): string {
  subscriptionCounter += 1;
  const rand = Math.random().toString(36).slice(2, 10);
  return `sub-${Date.now().toString(36)}-${rand}-${subscriptionCounter}`;
}

function emit(entry: StreamEntry, patch: Partial<TaskStreamSnapshot>): void {
  entry.snapshot = { ...entry.snapshot, ...patch };
  for (const listener of [...entry.listeners]) listener();
}

function onFrame(entry: StreamEntry, subscriptionId: string, frame: TaskEventFrame): void {
  if (entry.subscriptionId !== subscriptionId) return;
  const merged = mergeTaskEventFrame(entry.snapshot.events, entry.snapshot.lastEventId, frame);
  if (!merged.changed) return;
  emit(entry, {
    events: merged.events,
    lastEventId: merged.lastEventId,
    errorMessage: null,
  });
}

function onStatus(entry: StreamEntry, subscriptionId: string, status: StreamStatusEvent): void {
  if (entry.subscriptionId !== subscriptionId) return;
  if (status.status === 'connecting') {
    emit(entry, { status: 'connecting', subscribed: true, errorMessage: null });
    return;
  }
  if (status.status === 'connected') {
    emit(entry, { status: 'connected', subscribed: true, errorMessage: null });
    return;
  }
  if (status.status === 'reconnecting') {
    emit(entry, {
      status: 'reconnecting',
      subscribed: true,
      reconnects: entry.snapshot.reconnects + 1,
      errorMessage: status.message ?? null,
    });
    return;
  }
  if (status.status === 'error') {
    entry.started = false;
    entry.subscriptionId = null;
    emit(entry, {
      status: 'error',
      subscribed: false,
      errorMessage: status.message ?? '事件流连接失败',
    });
    return;
  }
  // closed
  entry.started = false;
  entry.subscriptionId = null;
  emit(entry, { status: 'closed', subscribed: false });
}

function startEntry(entry: StreamEntry): void {
  let bridge;
  try {
    bridge = getBridge();
  } catch (exc) {
    emit(entry, {
      status: 'error',
      subscribed: false,
      errorMessage: exc instanceof Error ? exc.message : '桌面桥不可用',
    });
    return;
  }
  const subscriptionId = makeSubscriptionId();
  entry.subscriptionId = subscriptionId;
  entry.started = true;
  emit(entry, { status: 'connecting', subscribed: true, errorMessage: null });
  const cursor = entry.snapshot.lastEventId > 0 ? entry.snapshot.lastEventId : null;
  void bridge
    .startTaskEvents(
      entry.snapshot.taskId,
      subscriptionId,
      cursor,
      (frame) => onFrame(entry, subscriptionId, frame),
      (status) => onStatus(entry, subscriptionId, status),
    )
    .then((res) => {
      if (!res.ok && entry.subscriptionId === subscriptionId) {
        entry.started = false;
        entry.subscriptionId = null;
        emit(entry, {
          status: 'error',
          subscribed: false,
          errorMessage: res.error.message,
        });
      }
    })
    .catch(() => {
      if (entry.subscriptionId === subscriptionId) {
        entry.started = false;
        entry.subscriptionId = null;
        emit(entry, { status: 'error', subscribed: false, errorMessage: '无法建立事件订阅' });
      }
    });
}

function ensureEntry(taskId: string): StreamEntry {
  let entry = entries.get(taskId);
  if (!entry) {
    entry = {
      snapshot: { ...EMPTY_TASK_STREAM, taskId },
      listeners: new Set(),
      subscriptionId: null,
      refCount: 0,
      started: false,
    };
    entries.set(taskId, entry);
  }
  return entry;
}

export function subscribeTaskStream(taskId: string, listener: () => void): () => void {
  const entry = ensureEntry(taskId);
  entry.listeners.add(listener);
  entry.refCount += 1;
  if (!entry.started) startEntry(entry);
  return () => {
    const current = entries.get(taskId);
    if (!current) return;
    current.listeners.delete(listener);
    current.refCount = Math.max(0, current.refCount - 1);
    if (current.refCount === 0 && current.subscriptionId) {
      const subId = current.subscriptionId;
      current.subscriptionId = null;
      current.started = false;
      try {
        getBridge().stopTaskEvents(subId);
      } catch {
        // bridge unavailable during teardown
      }
      emit(current, { status: 'closed', subscribed: false });
    }
  };
}

export function getTaskStreamSnapshot(taskId: string): TaskStreamSnapshot {
  return entries.get(taskId)?.snapshot ?? EMPTY_TASK_STREAM;
}

/** Restart a closed stream after a control action (e.g. retry of a failed task). */
export function restartTaskStream(taskId: string): void {
  const entry = entries.get(taskId);
  if (!entry || entry.started || entry.refCount <= 0) return;
  startEntry(entry);
}

export function useTaskStream(taskId: string | null): TaskStreamSnapshot {
  const subscribe = useCallback(
    (onStoreChange: () => void) => {
      if (!taskId) return () => undefined;
      return subscribeTaskStream(taskId, onStoreChange);
    },
    [taskId],
  );
  const getSnapshot = useCallback(
    () => (taskId ? getTaskStreamSnapshot(taskId) : EMPTY_TASK_STREAM),
    [taskId],
  );
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** Test-only helper: clears cached streams between cases. */
export function resetTaskStreamStoreForTests(): void {
  entries.clear();
  subscriptionCounter = 0;
}
