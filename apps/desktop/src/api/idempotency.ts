/** Idempotency-Key helpers: one key per distinct logical request body, reused across retries. */

export interface IdempotencyAttempt {
  signature: string;
  key: string;
}

export function newIdempotencyKey(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === 'function') {
    return c.randomUUID();
  }
  return `k-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

export function resolveIdempotencyKey(
  previous: IdempotencyAttempt | null,
  signature: string,
  generate: () => string = newIdempotencyKey,
): { key: string; next: IdempotencyAttempt } {
  if (previous && previous.signature === signature) {
    return { key: previous.key, next: previous };
  }
  const key = generate();
  return { key, next: { signature, key } };
}
