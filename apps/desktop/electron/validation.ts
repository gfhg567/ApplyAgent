/** Strict validation of every value crossing the preload -> main IPC boundary. */

export class BridgeValidationError extends Error {
  public readonly code = 'INVALID_INPUT';

  constructor(message: string) {
    super(message);
    this.name = 'BridgeValidationError';
  }
}

const ID_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,119}$/;
const SUBSCRIPTION_RE = /^[A-Za-z0-9_-]{8,80}$/;
const IDEMPOTENCY_RE = /^[A-Za-z0-9_-]{8,120}$/;

export function assertRecord(value: unknown, label = 'payload'): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new BridgeValidationError(`${label} must be an object`);
  }
  return value as Record<string, unknown>;
}

export function assertId(value: unknown, label: string): string {
  if (typeof value !== 'string' || !ID_RE.test(value)) {
    throw new BridgeValidationError(`${label} has an invalid identifier format`);
  }
  return value;
}

export function assertSubscriptionId(value: unknown): string {
  if (typeof value !== 'string' || !SUBSCRIPTION_RE.test(value)) {
    throw new BridgeValidationError('subscriptionId has an invalid format');
  }
  return value;
}

export function assertIdempotencyKey(value: unknown): string {
  if (typeof value !== 'string' || !IDEMPOTENCY_RE.test(value)) {
    throw new BridgeValidationError('idempotencyKey has an invalid format');
  }
  return value;
}

export function assertString(
  value: unknown,
  label: string,
  opts: { min?: number; max: number },
): string {
  const min = opts.min ?? 1;
  if (typeof value !== 'string') {
    throw new BridgeValidationError(`${label} must be a string`);
  }
  if (value.length < min || value.length > opts.max) {
    throw new BridgeValidationError(`${label} length out of range`);
  }
  return value;
}

export function optionalString(
  value: unknown,
  label: string,
  opts: { min?: number; max: number },
): string | undefined {
  if (value === undefined || value === null) return undefined;
  return assertString(value, label, opts);
}

export function assertInt(
  value: unknown,
  label: string,
  opts: { min?: number; max?: number } = {},
): number {
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    throw new BridgeValidationError(`${label} must be an integer`);
  }
  if (opts.min !== undefined && value < opts.min) {
    throw new BridgeValidationError(`${label} is below minimum`);
  }
  if (opts.max !== undefined && value > opts.max) {
    throw new BridgeValidationError(`${label} is above maximum`);
  }
  return value;
}

export function optionalInt(
  value: unknown,
  label: string,
  opts: { min?: number; max?: number } = {},
): number | undefined {
  if (value === undefined || value === null) return undefined;
  return assertInt(value, label, opts);
}

export function assertBoolean(value: unknown, label: string): boolean {
  if (typeof value !== 'boolean') {
    throw new BridgeValidationError(`${label} must be a boolean`);
  }
  return value;
}

export function assertEnum<T extends string>(
  value: unknown,
  label: string,
  allowed: readonly T[],
): T {
  if (typeof value !== 'string' || !(allowed as readonly string[]).includes(value)) {
    throw new BridgeValidationError(`${label} is not an allowed value`);
  }
  return value as T;
}

export function optionalEnum<T extends string>(
  value: unknown,
  label: string,
  allowed: readonly T[],
): T | undefined {
  if (value === undefined || value === null) return undefined;
  return assertEnum(value, label, allowed);
}

export function assertFileName(value: unknown): string {
  if (typeof value !== 'string') {
    throw new BridgeValidationError('fileName must be a string');
  }
  const cleaned = value
    .replace(/[\u0000-\u001f\u007f]/g, '')
    .split(/[\\/]/)
    .pop()
    ?.trim();
  if (!cleaned || cleaned.length > 200 || cleaned === '.' || cleaned === '..') {
    throw new BridgeValidationError('fileName is invalid');
  }
  return cleaned;
}

export function assertBytes(value: unknown, maxBytes: number): Uint8Array {
  let bytes: Uint8Array;
  if (value instanceof Uint8Array) {
    bytes = value;
  } else if (value instanceof ArrayBuffer) {
    bytes = new Uint8Array(value);
  } else if (ArrayBuffer.isView(value)) {
    const view = value as ArrayBufferView;
    bytes = new Uint8Array(view.buffer, view.byteOffset, view.byteLength);
  } else {
    throw new BridgeValidationError('file bytes must be binary data');
  }
  if (bytes.byteLength <= 0) {
    throw new BridgeValidationError('file is empty');
  }
  if (bytes.byteLength > maxBytes) {
    throw new BridgeValidationError('file exceeds the upload size limit');
  }
  return bytes;
}

export const LLM_MODES = ['off', 'local', 'cloud', 'hybrid'] as const;
export const LLM_TARGETS = ['local', 'cloud'] as const;
export const SENSITIVITY_LEVELS = ['public', 'private', 'secret'] as const;
export const REMEMBER_SCOPES = ['task_only', 'job_scope', 'profile'] as const;
export const FORM_TYPES = ['standard', 'dynamic', 'multistep'] as const;
export const MEMORY_KINDS = [
  'profile',
  'private',
  'preference',
  'semantic',
  'episodic',
] as const;
export const TASK_STATES = [
  'queued',
  'running',
  'waiting_human',
  'paused',
  'review',
  'submitting',
  'verifying',
  'succeeded',
  'failed',
  'cancelled',
] as const;
export const REQUEST_STATUSES = ['pending', 'resolved', 'all'] as const;
