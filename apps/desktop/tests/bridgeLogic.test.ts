// @vitest-environment node
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it, vi } from 'vitest';
import { IPC, type ApplyAgentBridge } from '../shared/protocol';
import { ApiClientError, describeApiError } from '../src/api/bridge';
import { newIdempotencyKey, resolveIdempotencyKey } from '../src/api/idempotency';
import { performTaskAction } from '../src/api/taskActions';
import * as V from '../electron/validation';

describe('validation boundary', () => {
  it('rejects path traversal / malformed identifiers', () => {
    expect(V.assertId('task-abc123', 'taskId')).toBe('task-abc123');
    expect(() => V.assertId('../secrets', 'taskId')).toThrow(V.BridgeValidationError);
    expect(() => V.assertId('task id', 'taskId')).toThrow(V.BridgeValidationError);
    expect(() => V.assertId('', 'taskId')).toThrow(V.BridgeValidationError);
  });

  it('validates idempotency keys, filenames and upload bytes', () => {
    const key = newIdempotencyKey();
    expect(V.assertIdempotencyKey(key)).toBe(key);
    expect(() => V.assertIdempotencyKey('short')).toThrow();
    expect(V.assertFileName('..\\..\\evil/resume.pdf')).toBe('resume.pdf');
    expect(() => V.assertFileName('   ')).toThrow();
    expect(() => V.assertBytes(new Uint8Array(0), 10)).toThrow();
    expect(() => V.assertBytes(new Uint8Array(11), 10)).toThrow();
    expect(V.assertBytes(new Uint8Array([1, 2, 3]), 10)).toHaveLength(3);
  });

  it('keeps preload channel literals in sync with shared/protocol.ts IPC constants', () => {
    const preloadPath = fileURLToPath(new URL('../electron/preload.ts', import.meta.url));
    const source = readFileSync(preloadPath, 'utf8');
    for (const channel of Object.values(IPC)) {
      expect(source).toContain(`'${channel}'`);
    }
  });
});

describe('idempotency keys', () => {
  it('reuses the same key for identical payloads and rotates when payload changes', () => {
    let counter = 0;
    const generate = () => `key-${++counter}`;
    const first = resolveIdempotencyKey(null, '{"a":1}', generate);
    const retry = resolveIdempotencyKey(first.next, '{"a":1}', generate);
    expect(retry.key).toBe(first.key);
    const changed = resolveIdempotencyKey(retry.next, '{"a":1,"confirm_duplicate":true}', generate);
    expect(changed.key).not.toBe(first.key);
    expect(changed.key).toBe('key-2');
  });
});

describe('error mapping & task actions', () => {
  it('maps backend error codes to actionable Chinese messages', () => {
    const err = new ApiClientError(409, {
      code: 'VERSION_CONFLICT',
      message: 'raw',
      retryable: false,
      trace_id: 'tr-1',
    });
    expect(describeApiError(err)).toContain('刚在别处被更新');
    expect(describeApiError(new Error('boom'))).toBe('boom');
  });

  it('forwards expected_revision to the matching explicit bridge action', async () => {
    const startTask = vi.fn(async () => ({ ok: true as const, status: 202, data: {} }));
    const verifyTask = vi.fn(async () => ({ ok: true as const, status: 202, data: {} }));
    const bridge = { startTask, verifyTask } as unknown as ApplyAgentBridge;
    await performTaskAction(bridge, 'start', 'task-1', 4);
    await performTaskAction(bridge, 'verify', 'task-1', 9);
    expect(startTask).toHaveBeenCalledWith('task-1', { expected_revision: 4 });
    expect(verifyTask).toHaveBeenCalledWith('task-1', { expected_revision: 9 });
  });
});
