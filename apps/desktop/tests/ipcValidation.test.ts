// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { mkdtemp, mkdir, readFile, readdir, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { IPC, type AppEnvironment } from '../shared/protocol';
import { registerIpcHandlers } from '../electron/ipc';

interface ApiEnvelope {
  ok: boolean;
  status?: number;
  data?: Record<string, unknown>;
  error?: { code: string; message: string };
}

interface RecordedCall {
  method: string;
  path: string;
  opts: Record<string, unknown>;
}

type Handler = (event: unknown, ...args: unknown[]) => unknown;

function createHarness(
  overrideRequest?: (method: string, path: string, opts?: Record<string, unknown>) => Promise<unknown>,
  onTakeoverRequired?: (taskId: string, kind: 'login' | 'captcha') => void,
  overrideOpenStream?: (path: string, opts: { signal: AbortSignal }) => Promise<Response>,
  extra?: {
    openExternal?: (url: string) => Promise<void> | void;
    mode?: 'production' | 'local-mock';
    appDataDir?: string;
    dialog?: {
      saveFile: (
        defaultFileName: string,
        filters?: Array<{ name: string; extensions: string[] }>,
      ) => Promise<string | null>;
      openFile: (filters?: Array<{ name: string; extensions: string[] }>) => Promise<string | null>;
    };
    recentLogs?: () => string[];
    relaunch?: () => Promise<void> | void;
  },
) {
  const handlers = new Map<string, Handler>();
  const calls: RecordedCall[] = [];
  const ipcMain = {
    handle(channel: string, listener: Handler) {
      handlers.set(channel, listener);
    },
    removeHandler(channel: string) {
      handlers.delete(channel);
    },
  };
  const client = {
    async request(method: string, path: string, opts: Record<string, unknown> = {}) {
      calls.push({ method, path, opts });
      if (overrideRequest) return overrideRequest(method, path, opts);
      return { ok: true, status: 200, data: { path } };
    },
    async openStream(_path: string, opts: { signal: AbortSignal }) {
      if (overrideOpenStream) return overrideOpenStream(_path, opts);
      return new Promise<Response>((_resolve, reject) => {
        opts.signal.addEventListener('abort', () => reject(new Error('aborted')), { once: true });
      });
    },
  };
  const env: AppEnvironment = {
    appVersion: '0.4.0',
    mode: extra?.mode ?? 'local-mock',
    mockAtsBaseUrl: 'http://127.0.0.1:9',
  };
  const registration = registerIpcHandlers({
    ipcMain: ipcMain as never,
    client: client as never,
    env,
    maxUploadBytes: 5 * 1024 * 1024,
    getWindow: () => null,
    onTakeoverRequired,
    openExternal: extra?.openExternal,
    appDataDir: extra?.appDataDir,
    dialog: extra?.dialog,
    recentLogs: extra?.recentLogs,
    relaunch: extra?.relaunch,
  });
  const invoke = async (channel: string, ...args: unknown[]): Promise<ApiEnvelope> => {
    const listener = handlers.get(channel);
    if (!listener) throw new Error(`no handler registered for ${channel}`);
    return (await listener(null, ...args)) as ApiEnvelope;
  };
  return { handlers, calls, invoke, registration, env };
}

async function expectInvalid(
  harness: ReturnType<typeof createHarness>,
  channel: string,
  ...args: unknown[]
): Promise<void> {
  const before = harness.calls.length;
  const res = await harness.invoke(channel, ...args);
  expect(res.ok, `${channel} should reject ${JSON.stringify(args)}`).toBe(false);
  expect(res.error?.code).toBe('INVALID_INPUT');
  expect(harness.calls.length).toBe(before);
}

const VALID_KEY = 'idem-key-12345678';
const BYTES = new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d]);

describe('IPC handler whitelist', () => {
  it('registers exactly the fixed business channels and no generic proxy', () => {
    const harness = createHarness();
    const channels = [...harness.handlers.keys()].sort();
    const expected = Object.values(IPC)
      .filter((channel) => channel !== IPC.eventsFrame && channel !== IPC.eventsStatus && channel !== IPC.notificationSelectTask)
      .sort();
    expect(channels).toEqual(expected);
    expect(channels).toHaveLength(80);
    for (const forbidden of ['ag:request', 'ag:fetch', 'ag:ipc', 'ag:invoke', 'ag:http']) {
      expect(channels).not.toContain(forbidden);
    }
    harness.registration.dispose();
    expect(harness.handlers.size).toBe(0);
  });
});

describe('IPC malicious / out-of-range / oversized input rejection', () => {
  it('rejects malformed identifiers on every id-taking channel', async () => {
    const h = createHarness();
    const badIds: unknown[] = ['../secrets', 'a/b', 'a b', '', 123, null, 'a'.repeat(121), 'a.b', ['task-1']];
    const channels = [
      IPC.resumesGet,
      IPC.profileConfirmRevision,
      IPC.memoriesGet,
      IPC.memoriesDelete,
      IPC.tasksGet,
      IPC.tasksStart,
      IPC.tasksPause,
      IPC.tasksResume,
      IPC.tasksCancel,
      IPC.tasksRetry,
      IPC.tasksVerify,
      IPC.tasksListRequests,
      IPC.tasksAnswer,
      IPC.tasksTakeoverContinue,
      IPC.tasksTakeoverOpen,
      IPC.tasksGetReview,
      IPC.tasksApprove,
      IPC.applicationListsGet,
      IPC.applicationListsStart,
      IPC.applicationListsPause,
      IPC.applicationListsSkipItem,
      IPC.applicationListsRetryItem,
      IPC.applicationListsReorder,
    ];
    for (const channel of channels) {
      for (const bad of badIds) {
        await expectInvalid(h, channel, bad, { expected_revision: 0 }, VALID_KEY);
      }
    }
    h.registration.dispose();
  });

  it('rejects out-of-range, fractional, non-integer and missing expected_revision', async () => {
    const h = createHarness();
    const badInputs: unknown[] = [
      null,
      undefined,
      [],
      {},
      { expected_revision: -1 },
      { expected_revision: 1.5 },
      { expected_revision: Number.NaN },
      { expected_revision: Number.POSITIVE_INFINITY },
      { expected_revision: 1_000_000_001 },
      { expected_revision: '0' },
    ];
    for (const channel of [
      IPC.tasksStart,
      IPC.tasksPause,
      IPC.tasksResume,
      IPC.tasksCancel,
      IPC.tasksRetry,
      IPC.tasksVerify,
      IPC.tasksTakeoverContinue,
    ]) {
      for (const bad of badInputs) {
        await expectInvalid(h, channel, 'task-abc123', bad);
      }
    }
    for (const bad of badInputs) {
      await expectInvalid(h, IPC.profilePatchField, 'field-1', { value: '深圳', ...(bad as object) });
      await expectInvalid(h, IPC.tasksApprove, 'task-abc123', {
        review_id: 'rev-1',
        digest: 'abcdef1234567890',
        ...(bad as object),
      });
    }
    h.registration.dispose();
  });

  it('rejects oversized strings, invalid enums and missing fields across payload channels', async () => {
    const h = createHarness();

    // tasksCreate
    const longUrl = `https://example.com/${'a'.repeat(2100)}`;
    await expectInvalid(h, IPC.tasksCreate, { apply_url: 'short' }, VALID_KEY);
    await expectInvalid(h, IPC.tasksCreate, { apply_url: longUrl }, VALID_KEY);
    await expectInvalid(h, IPC.tasksCreate, {}, VALID_KEY);
    await expectInvalid(h, IPC.tasksCreate, { apply_url: 123 }, VALID_KEY);
    await expectInvalid(h, IPC.tasksCreate, null, VALID_KEY);
    await expectInvalid(h, IPC.tasksCreate, [], VALID_KEY);
    await expectInvalid(h, IPC.tasksCreate, { apply_url: 'https://example.com/apply' }, 'short');
    await expectInvalid(h, IPC.tasksCreate, { apply_url: 'https://example.com/apply' }, 'bad/key/with/slash');
    await expectInvalid(
      h,
      IPC.tasksCreate,
      {
        apply_url: 'https://example.com/apply',
        title: 'x'.repeat(201),
      },
      VALID_KEY,
    );
    await expectInvalid(
      h,
      IPC.tasksCreate,
      { apply_url: 'https://example.com/apply', form_type: 'evil' },
      VALID_KEY,
    );
    await expectInvalid(
      h,
      IPC.tasksCreate,
      { apply_url: 'https://example.com/apply', resume_version_id: '../secrets' },
      VALID_KEY,
    );
    await expectInvalid(
      h,
      IPC.tasksCreate,
      { apply_url: 'https://example.com/apply', confirm_duplicate: 'true' },
      VALID_KEY,
    );
    await expectInvalid(
      h,
      IPC.tasksCreate,
      { apply_url: 'https://example.com/apply', site_authorized: 'yes' },
      VALID_KEY,
    );

    // authorized site revocation rejects non-https / malformed origins
    for (const bad of [
      'http://example.com:80',
      'https://example.com/path',
      'https://user@example.com:443',
      'not-an-origin',
      '',
      123,
      ['https://example.com:443'],
    ]) {
      await expectInvalid(h, IPC.sitesRevokeAuthorized, bad);
    }

    // AI chat validation
    for (const badId of ['../secrets', 'conv/bad', 'conv bad', '', 123, ['conv-1']]) {
      await expectInvalid(h, IPC.chatGetConversation, badId);
      await expectInvalid(h, IPC.chatDeleteConversation, badId);
    }
    await expectInvalid(h, IPC.chatSendMessage, null);
    await expectInvalid(h, IPC.chatSendMessage, {});
    await expectInvalid(h, IPC.chatSendMessage, { content: '' });
    await expectInvalid(h, IPC.chatSendMessage, { content: 'x'.repeat(4001) });
    await expectInvalid(h, IPC.chatSendMessage, { content: '你好', conversation_id: '../secrets' });
    await expectInvalid(h, IPC.chatSendMessage, { content: '你好', task_id: '../secrets' });
    await expectInvalid(h, IPC.chatSendMessage, { content: 123 });
    await expectInvalid(h, IPC.tasksGetChat, '../tasks');
    for (const bad of [
      { code: '123', expected_revision: 1 },
      { code: '123456789', expected_revision: 1 },
      { code: 'abc def', expected_revision: 1 },
      { code: '12ab-', expected_revision: 1 },
      { code: '123456', expected_revision: -1 },
      { code: '123456', expected_revision: 1, request_id: '../bad' },
      { code: 123456, expected_revision: 1 },
    ]) {
      await expectInvalid(h, IPC.tasksSubmitVerification, 'task-abc123', bad);
    }
    for (const bad of [
      null,
      [],
      { request_id: '../bad' },
      { expected_revision: -1 },
      { expected_revision: '3' },
    ]) {
      await expectInvalid(h, IPC.tasksSendVerification, 'task-abc123', bad);
    }

    // answers
    await expectInvalid(h, IPC.tasksAnswer, 'task-1', { request_id: 'req-1', answer: '' }, VALID_KEY);
    await expectInvalid(
      h,
      IPC.tasksAnswer,
      'task-1',
      { request_id: 'req-1', answer: 'x'.repeat(4001), expected_revision: 0 },
      VALID_KEY,
    );
    await expectInvalid(
      h,
      IPC.tasksAnswer,
      'task-1',
      { request_id: 'req-1', answer: 'ok', remember_scope: 'everywhere', expected_revision: 0 },
      VALID_KEY,
    );
    await expectInvalid(
      h,
      IPC.tasksAnswer,
      'task-1',
      { request_id: 'req-1', answer: 'ok', sensitivity: 'top-secret', expected_revision: 0 },
      VALID_KEY,
    );
    await expectInvalid(
      h,
      IPC.tasksAnswer,
      'task-1',
      { request_id: 'req-1', answer: 'ok', expected_revision: 0 },
      'bad key',
    );

    // takeover profile clearing: only isolated lowercase profile names are accepted
    for (const bad of ['../boss', 'BOSS', 'a/b', '', 'a'.repeat(33), 123, ['boss'], {}]) {
      await expectInvalid(h, IPC.takeoverClearSession, bad);
    }

    // approve
    await expectInvalid(
      h,
      IPC.tasksApprove,
      'task-1',
      { review_id: 'rev-1', digest: 'short', expected_revision: 0 },
      VALID_KEY,
    );
    await expectInvalid(
      h,
      IPC.tasksApprove,
      'task-1',
      { review_id: 'rev-1', digest: 'a'.repeat(129), expected_revision: 0 },
      VALID_KEY,
    );

    // memories
    await expectInvalid(h, IPC.memoriesCreate, { mem_key: 'k'.repeat(121), value: 'v' });
    await expectInvalid(h, IPC.memoriesCreate, { mem_key: 'k', kind: 'evil', value: 'v' });
    await expectInvalid(h, IPC.memoriesCreate, { mem_key: 'k', scope_type: 'evil', value: 'v' });
    await expectInvalid(h, IPC.memoriesCreate, { mem_key: 'k', value: 'x'.repeat(4001) });
    await expectInvalid(h, IPC.memoriesCreate, { mem_key: 'k', value: 'v', sensitivity: 'evil' });
    await expectInvalid(h, IPC.memoriesPatch, 'mem-1', { expected_revision: 1 });
    await expectInvalid(h, IPC.memoriesPatch, 'mem-1', { expected_revision: 1, value: 'x'.repeat(4001) });
    await expectInvalid(h, IPC.memoriesPatch, 'mem-1', { expected_revision: 1, accept_conflict: 'yes' });
    await expectInvalid(h, IPC.memoriesPatch, 'mem-1', { expected_revision: 0, value: 'ok' });

    // profile
    await expectInvalid(h, IPC.profilePatchField, 'field-1', { value: '', expected_revision: 0 });
    await expectInvalid(h, IPC.profilePatchField, 'field-1', { value: 'x'.repeat(4001), expected_revision: 0 });
    await expectInvalid(h, IPC.profilePatchField, 'field-1', {
      value: 'ok',
      expected_revision: 0,
      sensitivity: 'evil',
    });
    await expectInvalid(h, IPC.profileUpsertField, { field_key: '../bad', value: 'x' });
    await expectInvalid(h, IPC.profileUpsertField, { field_key: 'BadKey', value: 'x' });
    await expectInvalid(h, IPC.profileUpsertField, { field_key: 'ethnicity', value: '' });
    await expectInvalid(h, IPC.profileUpsertField, {
      field_key: 'ethnicity',
      value: 'x'.repeat(4001),
    });
    await expectInvalid(h, IPC.profileUpsertField, {
      field_key: 'ethnicity',
      value: '汉族',
      sensitivity: 'evil',
    });
    await expectInvalid(h, IPC.profileUpsertField, {
      field_key: 'ethnicity',
      entity_key: '../x',
      value: '汉族',
    });
    await expectInvalid(h, IPC.profileUploadPhoto, {
      fileName: 'photo.pdf',
      mimeType: 'application/pdf',
      bytes: BYTES,
    });
    await expectInvalid(h, IPC.profileUploadPhoto, {
      fileName: 'photo.png',
      mimeType: 'image/png',
      bytes: new Uint8Array(0),
    });
    for (const bad of ['../evil', 'family_x', 'family_', 'family_1234', 'FAMILY_1', 'self', 'other_1', '', 123, null, ['family_1'], {}]) {
      await expectInvalid(h, IPC.profileDeleteEntity, bad);
    }
    await expectInvalid(h, IPC.profileUploadAttachment, {
      fileName: '成绩单.exe',
      mimeType: 'application/x-msdownload',
      bytes: BYTES,
      category: 'transcript',
    });
    await expectInvalid(h, IPC.profileUploadAttachment, {
      fileName: '成绩单.pdf',
      mimeType: 'application/pdf',
      bytes: BYTES,
      category: 'evil',
    });
    await expectInvalid(h, IPC.profileUploadAttachment, {
      fileName: '成绩单.pdf',
      mimeType: 'application/pdf',
      bytes: new Uint8Array(0),
      category: 'transcript',
    });
    for (const bad of ['../evil', 'att-123', 'att-xyz', 'ATT-0123456789AB', '', 123, null, ['att-0123456789ab'], {}]) {
      await expectInvalid(h, IPC.profileDeleteAttachment, bad);
    }

    // registry
    await expectInvalid(h, IPC.companiesCreate, { name: '', category: 'c', industry: 'i', career_url: 'https://example.com' });
    await expectInvalid(h, IPC.companiesCreate, { name: 'n', category: 'c', industry: 'i', career_url: 'short' });
    await expectInvalid(h, IPC.jobsImport, { company_name: 'n', title: 'x'.repeat(201), apply_url: 'https://example.com/a' });
    await expectInvalid(h, IPC.jobsImport, { company_name: 'n', title: 't', apply_url: 'short' });

    // SSE
    await expectInvalid(h, IPC.eventsSubscribe, {
      taskId: '../secrets',
      subscriptionId: 'sub-abcdef12',
    });
    await expectInvalid(h, IPC.eventsSubscribe, {
      taskId: 'task-1',
      subscriptionId: 'short',
    });
    await expectInvalid(h, IPC.eventsSubscribe, {
      taskId: 'task-1',
      subscriptionId: 'sub-abcdef12',
      lastEventId: -1,
    });
    await expectInvalid(h, IPC.eventsSubscribe, {
      taskId: 'task-1',
      subscriptionId: 'sub-abcdef12',
      lastEventId: 1.5,
    });
    await expectInvalid(h, IPC.eventsSubscribe, {
      taskId: 'task-1',
      subscriptionId: 'sub-abcdef12',
      lastEventId: 2_000_000_000_000,
    });
    expect(h.calls).toHaveLength(0);
    h.registration.dispose();
  });

  it('rejects invalid list params and oversized cursors', async () => {
    const h = createHarness();
    for (const channel of [IPC.companiesList, IPC.jobsList, IPC.memoriesList, IPC.tasksList, IPC.applicationsList]) {
      await expectInvalid(h, channel, { limit: 0 });
      await expectInvalid(h, channel, { limit: 101 });
      await expectInvalid(h, channel, { limit: 1.5 });
      await expectInvalid(h, channel, { limit: '10' });
      await expectInvalid(h, channel, { cursor: 'c'.repeat(201) });
      await expectInvalid(h, channel, 'not-an-object');
    }
    await expectInvalid(h, IPC.jobsList, { company_id: '../secrets' });
    await expectInvalid(h, IPC.memoriesList, { kind: 'evil' });
    await expectInvalid(h, IPC.tasksList, { state: 'evil' });
    await expectInvalid(h, IPC.tasksListRequests, 'task-1', 'pending; drop table');
    expect(h.calls).toHaveLength(0);
    h.registration.dispose();
  });

  it('validates application list creation, control and reorder inputs strictly', async () => {
    const h = createHarness();
    const validItem = { apply_url: 'https://careers.example.com/apply/1' };
    const validCreate = { site_authorized: true, auto_start: false, items: [validItem] };

    await expectInvalid(h, IPC.applicationListsList, { limit: 0 });
    await expectInvalid(h, IPC.applicationListsList, { limit: 101 });
    await expectInvalid(h, IPC.applicationListsList, { limit: 1.5 });
    await expectInvalid(h, IPC.applicationListsList, { limit: '10' });
    await expectInvalid(h, IPC.applicationListsList, 'not-an-object');

    for (const bad of [
      null,
      undefined,
      [],
      {},
      'x',
      { ...validCreate, items: [] },
      { ...validCreate, items: 'nope' },
    ]) {
      await expectInvalid(h, IPC.applicationListsCreate, bad);
    }
    await expectInvalid(h, IPC.applicationListsCreate, {
      ...validCreate,
      items: Array.from({ length: 101 }, (_, index) => ({
        apply_url: `https://example.com/apply/${index}`,
      })),
    });
    await expectInvalid(h, IPC.applicationListsCreate, { ...validCreate, items: [null] });
    await expectInvalid(h, IPC.applicationListsCreate, {
      ...validCreate,
      items: [{ apply_url: 'short' }],
    });
    await expectInvalid(h, IPC.applicationListsCreate, {
      ...validCreate,
      items: [{ apply_url: `https://example.com/${'a'.repeat(2100)}` }],
    });
    await expectInvalid(h, IPC.applicationListsCreate, {
      ...validCreate,
      items: [{ apply_url: 123 }],
    });
    await expectInvalid(h, IPC.applicationListsCreate, {
      ...validCreate,
      items: [{ ...validItem, resume_version_id: '../secrets' }],
    });
    await expectInvalid(h, IPC.applicationListsCreate, {
      ...validCreate,
      items: [{ ...validItem, confirm_duplicate: 'yes' }],
    });
    await expectInvalid(h, IPC.applicationListsCreate, {
      ...validCreate,
      items: [{ ...validItem, company_name: 'x'.repeat(201) }],
    });
    await expectInvalid(h, IPC.applicationListsCreate, {
      ...validCreate,
      items: [{ ...validItem, title: 'x'.repeat(201) }],
    });
    await expectInvalid(h, IPC.applicationListsCreate, {
      ...validCreate,
      items: [{ ...validItem, batch_name: 'x'.repeat(121) }],
    });
    await expectInvalid(h, IPC.applicationListsCreate, {
      ...validCreate,
      items: [{ ...validItem, external_id: 'x'.repeat(121) }],
    });
    await expectInvalid(h, IPC.applicationListsCreate, { ...validCreate, name: 'x'.repeat(101) });
    await expectInvalid(h, IPC.applicationListsCreate, { ...validCreate, name: 123 });
    await expectInvalid(h, IPC.applicationListsCreate, { ...validCreate, site_authorized: 'yes' });
    await expectInvalid(h, IPC.applicationListsCreate, { ...validCreate, auto_start: 1 });
    await expectInvalid(h, IPC.applicationListsCreate, {
      auto_start: false,
      items: [validItem],
    });

    const badRevisions: unknown[] = [
      null,
      undefined,
      [],
      {},
      { expected_revision: -1 },
      { expected_revision: 1.5 },
      { expected_revision: Number.NaN },
      { expected_revision: 1_000_000_001 },
      { expected_revision: '0' },
    ];
    for (const channel of [IPC.applicationListsStart, IPC.applicationListsPause]) {
      for (const bad of badRevisions) {
        await expectInvalid(h, channel, 'list-abc123', bad);
      }
    }
    for (const channel of [IPC.applicationListsSkipItem, IPC.applicationListsRetryItem]) {
      for (const bad of badRevisions) {
        await expectInvalid(h, channel, 'list-abc123', 'item-abc123', bad);
      }
      for (const badItemId of ['../item', 'item/1', 'item 1', '', 123, null, ['item-1']]) {
        await expectInvalid(h, channel, 'list-abc123', badItemId, { expected_revision: 1 });
      }
    }
    for (const bad of badRevisions) {
      await expectInvalid(h, IPC.applicationListsReorder, 'list-abc123', {
        item_ids: ['item-1'],
        ...(bad as object),
      });
    }
    for (const badIds of [
      undefined,
      null,
      'item-1',
      [],
      Array.from({ length: 101 }, (_, index) => `item-${index}`),
      ['../secrets'],
      ['item-1', 'item-1'],
      ['item-1', 123],
    ]) {
      await expectInvalid(h, IPC.applicationListsReorder, 'list-abc123', {
        expected_revision: 1,
        item_ids: badIds,
      });
    }

    expect(h.calls).toHaveLength(0);
    h.registration.dispose();
  });

  it('validates resume uploads: MIME, filename, emptiness and byte limits', async () => {
    const h = createHarness();
    await expectInvalid(h, IPC.resumesUpload, { fileName: 'resume.pdf', mimeType: 'text/html', bytes: BYTES });
    await expectInvalid(h, IPC.resumesUpload, { fileName: '   ', mimeType: 'application/pdf', bytes: BYTES });
    await expectInvalid(h, IPC.resumesUpload, { fileName: '..', mimeType: 'application/pdf', bytes: BYTES });
    await expectInvalid(h, IPC.resumesUpload, {
      fileName: 'resume.pdf',
      mimeType: 'application/pdf',
      bytes: new Uint8Array(0),
    });
    await expectInvalid(h, IPC.resumesUpload, {
      fileName: 'resume.pdf',
      mimeType: 'application/pdf',
      bytes: new Uint8Array(5 * 1024 * 1024 + 1),
    });
    await expectInvalid(h, IPC.resumesUpload, { fileName: 'resume.pdf', mimeType: 'application/pdf', bytes: 'abc' });
    await expectInvalid(h, IPC.resumesUpload, {
      fileName: 'resume.pdf',
      mimeType: 'application/pdf',
      bytes: { length: 5 },
    });
    expect(h.calls).toHaveLength(0);

    const res = await h.invoke(IPC.resumesUpload, {
      fileName: '..\\..\\evil/resume.pdf',
      mimeType: 'application/pdf',
      bytes: BYTES,
    });
    expect(res.ok).toBe(true);
    expect(h.calls).toHaveLength(1);
    expect(h.calls[0].method).toBe('POST');
    expect(h.calls[0].path).toBe('/api/v1/resumes');
    expect(h.calls[0].opts.timeoutMs).toBe(60000);
    const form = h.calls[0].opts.formData as FormData;
    const file = form.get('file') as File;
    expect(file.name).toBe('resume.pdf');
    expect(file.type).toBe('application/pdf');
    harnessDispose(h);
  });
});

function harnessDispose(h: ReturnType<typeof createHarness>): void {
  h.registration.dispose();
}

describe('IPC valid request mapping and envelope hygiene', () => {
  it('maps valid business calls to fixed routes and strips unknown fields', async () => {
    const h = createHarness();

    const env = await h.invoke(IPC.env);
    expect(env).toEqual(h.env);
    expect(JSON.stringify(env)).not.toContain('token');

    await h.invoke(IPC.health);
    expect(h.calls.at(-1)).toMatchObject({ method: 'GET', path: '/api/v1/health' });

    await h.invoke(IPC.sitesListAuthorized);
    expect(h.calls.at(-1)).toMatchObject({ method: 'GET', path: '/api/v1/sites/authorized' });
    await h.invoke(IPC.sitesRevokeAuthorized, 'https://careers.example.com:443');
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/sites/authorized/revoke',
      opts: { body: { origin: 'https://careers.example.com:443' } },
    });

    await h.invoke(IPC.chatListConversations, { limit: 20 });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/chat/conversations',
      opts: { query: { limit: 20 } },
    });
    await h.invoke(IPC.chatGetConversation, 'conv-abc123');
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/chat/conversations/conv-abc123',
    });
    await h.invoke(IPC.chatSendMessage, {
      content: '帮我看看资料',
      conversation_id: 'conv-abc123',
      task_id: 'task-abc123',
      evil_extra: 'x',
    });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/chat/messages',
      opts: {
        body: {
          content: '帮我看看资料',
          conversation_id: 'conv-abc123',
          task_id: 'task-abc123',
        },
      },
    });
    expect(JSON.stringify(h.calls.at(-1))).not.toContain('evil_extra');
    await h.invoke(IPC.chatDeleteConversation, 'conv-abc123');
    expect(h.calls.at(-1)).toMatchObject({
      method: 'DELETE',
      path: '/api/v1/chat/conversations/conv-abc123',
    });
    await h.invoke(IPC.tasksGetChat, 'task-abc123');
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/tasks/task-abc123/chat',
    });
    await h.invoke(IPC.tasksSubmitVerification, 'task-abc123', {
      code: '123456',
      request_id: 'req-1',
      expected_revision: 3,
      evil_extra: 'x',
    });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/tasks/task-abc123/verification-code',
      opts: {
        body: { code: '123456', request_id: 'req-1', expected_revision: 3 },
      },
    });
    expect(JSON.stringify(h.calls.at(-1))).not.toContain('evil_extra');

    await h.invoke(IPC.tasksSendVerification, 'task-abc123', {
      request_id: 'req-1',
      expected_revision: 3,
      evil_extra: 'x',
    });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/tasks/task-abc123/verification-code/send',
      opts: {
        body: { request_id: 'req-1', expected_revision: 3 },
      },
    });
    expect(JSON.stringify(h.calls.at(-1))).not.toContain('evil_extra');

    await h.invoke(IPC.tasksGet, 'task-abc123');
    expect(h.calls.at(-1)).toMatchObject({ method: 'GET', path: '/api/v1/tasks/task-abc123' });

    await h.invoke(IPC.tasksStart, 'task-abc123', { expected_revision: 4 });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/tasks/task-abc123/start',
      opts: { body: { expected_revision: 4 } },
    });

    await h.invoke(IPC.tasksCreate, {
      apply_url: 'https://example.com/apply/1',
      company_name: '示例企业',
      title: '后端工程师',
      form_type: 'multistep',
      token: 'should-not-forward',
      evil_extra: 'x',
    }, VALID_KEY);
    const createCall = h.calls.at(-1);
    expect(createCall).toMatchObject({
      method: 'POST',
      path: '/api/v1/tasks',
      opts: { idempotencyKey: VALID_KEY },
    });
    const createBody = createCall?.opts.body as Record<string, unknown>;
    expect(createBody).toEqual({
      apply_url: 'https://example.com/apply/1',
      company_name: '示例企业',
      title: '后端工程师',
      form_type: 'multistep',
      confirm_duplicate: false,
    });
    expect(JSON.stringify(createCall)).not.toContain('should-not-forward');

    await h.invoke(
      IPC.tasksCreate,
      {
        apply_url: 'https://careers.example.com/apply/9',
        site_authorized: true,
      },
      VALID_KEY,
    );
    expect((h.calls.at(-1)?.opts.body as Record<string, unknown>).site_authorized).toBe(true);

    await h.invoke(IPC.tasksAnswer, 'task-abc123', {
      request_id: 'req-1',
      answer: '2027-03-01',
      remember_scope: 'profile',
      sensitivity: 'private',
      expected_revision: 2,
    }, VALID_KEY);
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/tasks/task-abc123/answers',
      opts: {
        idempotencyKey: VALID_KEY,
        body: {
          request_id: 'req-1',
          answer: '2027-03-01',
          remember_scope: 'profile',
          sensitivity: 'private',
          expected_revision: 2,
        },
      },
    });

    await h.invoke(IPC.tasksTakeoverContinue, 'task-abc123', { expected_revision: 5 });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/tasks/task-abc123/takeover/continue',
      opts: { body: { expected_revision: 5 } },
    });

    await h.invoke(IPC.tasksTakeoverOpen, 'task-abc123');
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/tasks/task-abc123/takeover/open',
      opts: { body: {} },
    });

    await h.invoke(IPC.takeoverClearSession);
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/browser-profiles/clear',
      opts: { body: {} },
    });
    await h.invoke(IPC.takeoverClearSession, 'boss');
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/browser-profiles/clear',
      opts: { body: { profile: 'boss' } },
    });

    await h.invoke(IPC.tasksApprove, 'task-abc123', {
      review_id: 'review-1',
      digest: 'abcdef1234567890',
      expected_revision: 3,
    }, VALID_KEY);
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/tasks/task-abc123/approve',
      opts: { idempotencyKey: VALID_KEY },
    });

    await h.invoke(IPC.memoriesPatch, 'mem-1', { expected_revision: 2, value: '云原生后端' });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'PATCH',
      path: '/api/v1/memories/mem-1',
      opts: { body: { expected_revision: 2, value: '云原生后端' } },
    });

    await h.invoke(IPC.profileDeleteEntity, 'family_12');
    expect(h.calls.at(-1)).toMatchObject({
      method: 'DELETE',
      path: '/api/v1/profile/entities/family_12',
    });
    await h.invoke(IPC.profileDeleteEntity, 'proj_2');
    expect(h.calls.at(-1)).toMatchObject({
      method: 'DELETE',
      path: '/api/v1/profile/entities/proj_2',
    });

    await h.invoke(IPC.profileListAttachments);
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/profile/attachments',
    });
    const uploadAttachment = await h.invoke(IPC.profileUploadAttachment, {
      fileName: '成绩单.pdf',
      mimeType: 'application/pdf',
      bytes: BYTES,
      category: 'transcript',
    });
    expect(uploadAttachment.ok).toBe(true);
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/profile/attachments',
    });
    await h.invoke(IPC.profileDeleteAttachment, 'att-0123456789ab');
    expect(h.calls.at(-1)).toMatchObject({
      method: 'DELETE',
      path: '/api/v1/profile/attachments/att-0123456789ab',
    });

    await h.invoke(IPC.tasksList, { state: 'review', limit: 10, cursor: null });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/tasks',
      opts: { query: { state: 'review', limit: 10 } },
    });

    await h.invoke(IPC.tasksHumanInbox);
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/human-inbox',
    });

    const garbageUnsubscribe = await h.invoke(IPC.eventsUnsubscribe, { subscriptionId: 123 });
    expect(garbageUnsubscribe.ok).toBe(true);
    h.registration.dispose();
  });

  it('maps valid application list calls to fixed routes and strips unknown fields', async () => {
    const h = createHarness();

    await h.invoke(IPC.applicationListsList, { limit: 30, evil_extra: 'x' });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/application-lists',
      opts: { query: { limit: 30 } },
    });
    await h.invoke(IPC.applicationListsList);
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/application-lists',
      opts: { query: {} },
    });

    await h.invoke(IPC.applicationListsGet, 'list-abc123');
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/application-lists/list-abc123',
    });

    await h.invoke(IPC.applicationListsCreate, {
      name: '春招第一批',
      site_authorized: true,
      auto_start: true,
      token: 'should-not-forward',
      items: [
        {
          apply_url: 'https://careers.example.com/apply/1',
          company_name: '示例科技',
          title: '后端工程师',
          resume_version_id: 'resume-1',
          batch_name: '2027 校招',
          external_id: 'ext-1',
          confirm_duplicate: true,
          evil_extra: 'x',
        },
        { apply_url: 'https://careers.example.com/apply/2' },
      ],
      evil_extra: 'x',
    });
    const createCall = h.calls.at(-1);
    expect(createCall).toMatchObject({ method: 'POST', path: '/api/v1/application-lists' });
    expect(createCall?.opts.body).toEqual({
      name: '春招第一批',
      site_authorized: true,
      auto_start: true,
      items: [
        {
          apply_url: 'https://careers.example.com/apply/1',
          company_name: '示例科技',
          title: '后端工程师',
          resume_version_id: 'resume-1',
          batch_name: '2027 校招',
          external_id: 'ext-1',
          confirm_duplicate: true,
        },
        {
          apply_url: 'https://careers.example.com/apply/2',
          company_name: null,
          title: null,
          resume_version_id: null,
          batch_name: null,
          external_id: null,
          confirm_duplicate: false,
        },
      ],
    });
    expect(JSON.stringify(createCall)).not.toContain('should-not-forward');
    expect(JSON.stringify(createCall)).not.toContain('evil_extra');

    await h.invoke(IPC.applicationListsStart, 'list-abc123', { expected_revision: 2 });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/application-lists/list-abc123/start',
      opts: { body: { expected_revision: 2 } },
    });

    await h.invoke(IPC.applicationListsPause, 'list-abc123', { expected_revision: 3 });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/application-lists/list-abc123/pause',
      opts: { body: { expected_revision: 3 } },
    });

    await h.invoke(IPC.applicationListsSkipItem, 'list-abc123', 'item-abc123', {
      expected_revision: 4,
    });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/application-lists/list-abc123/items/item-abc123/skip',
      opts: { body: { expected_revision: 4 } },
    });

    await h.invoke(IPC.applicationListsRetryItem, 'list-abc123', 'item-abc123', {
      expected_revision: 5,
    });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/application-lists/list-abc123/items/item-abc123/retry',
      opts: { body: { expected_revision: 5 } },
    });

    await h.invoke(IPC.applicationListsReorder, 'list-abc123', {
      expected_revision: 6,
      item_ids: ['item-2', 'item-1'],
      evil_extra: 'x',
    });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'PATCH',
      path: '/api/v1/application-lists/list-abc123/items/reorder',
      opts: { body: { expected_revision: 6, item_ids: ['item-2', 'item-1'] } },
    });
    expect(JSON.stringify(h.calls.at(-1))).not.toContain('evil_extra');

    h.registration.dispose();
  });

  it('subscribes SSE only with sanitized ids and cleans up on dispose', async () => {
    const h = createHarness();
    const res = await h.invoke(IPC.eventsSubscribe, {
      taskId: 'task-abc123',
      subscriptionId: 'sub-abcdef12',
      lastEventId: 5,
    });
    expect(res.ok).toBe(true);
    await h.registration.dispose();
    expect(h.handlers.size).toBe(0);
  });

  it('notifies main process only for login/captcha human.requested frames', async () => {
    const encoder = new TextEncoder();
    const sse = (id: number, kind: string) =>
      `id: ${id}\nevent: human.requested\ndata: ${JSON.stringify({
        task_id: 'task-1',
        revision: id,
        timestamp: '2026-12-17T10:00:00+00:00',
        payload: { request_id: `req-${id}`, kind, field_key: `portal_${kind}` },
      })}\n\n`;
    const alerts: Array<[string, string]> = [];
    const h = createHarness(undefined, (taskId, kind) => alerts.push([taskId, kind]), async () => {
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(encoder.encode(sse(1, 'login') + sse(2, 'captcha') + sse(3, 'missing_field')));
          controller.close();
        },
      });
      return new Response(stream, {
        status: 200,
        headers: { 'Content-Type': 'text/event-stream' },
      });
    });
    await h.invoke(IPC.eventsSubscribe, {
      taskId: 'task-1',
      subscriptionId: 'sub-abcdef12',
      lastEventId: 0,
    });
    const deadline = Date.now() + 1500;
    while (alerts.length < 2 && Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    expect(alerts).toEqual([
      ['task-1', 'login'],
      ['task-1', 'captcha'],
    ]);
    h.registration.dispose();
  });

  it('validates model settings and connection-test inputs strictly', async () => {
    const h = createHarness();
    const validSettings = {
      mode: 'hybrid',
      local_base_url: 'http://127.0.0.1:11434/v1',
      local_model: 'qwen3.5:9b',
      cloud_base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
      cloud_model: 'qwen-plus',
    };
    await expectInvalid(h, IPC.settingsUpdateLlm, null);
    await expectInvalid(h, IPC.settingsUpdateLlm, []);
    await expectInvalid(h, IPC.settingsUpdateLlm, { ...validSettings, mode: 'evil' });
    await expectInvalid(h, IPC.settingsUpdateLlm, { ...validSettings, local_model: '' });
    await expectInvalid(h, IPC.settingsUpdateLlm, { ...validSettings, local_base_url: 'x'.repeat(513) });
    await expectInvalid(h, IPC.settingsUpdateLlm, { ...validSettings, cloud_api_key: 123 });
    await expectInvalid(h, IPC.settingsUpdateLlm, { ...validSettings, cloud_api_key: 'k'.repeat(513) });
    await expectInvalid(h, IPC.settingsUpdateLlm, { ...validSettings, clear_cloud_api_key: 'yes' });

    await expectInvalid(h, IPC.settingsTestLlm, null);
    await expectInvalid(h, IPC.settingsTestLlm, { target: 'evil', base_url: validSettings.local_base_url, model: 'm' });
    await expectInvalid(h, IPC.settingsTestLlm, { target: 'local', base_url: 'short', model: 'm' });
    await expectInvalid(h, IPC.settingsTestLlm, { target: 'local', base_url: validSettings.local_base_url, model: '' });
    await expectInvalid(h, IPC.settingsTestLlm, {
      target: 'cloud',
      base_url: validSettings.cloud_base_url,
      model: 'm',
      api_key: 'k'.repeat(513),
    });
    expect(h.calls).toHaveLength(0);

    await h.invoke(IPC.settingsGetLlm);
    expect(h.calls.at(-1)).toMatchObject({ method: 'GET', path: '/api/v1/settings/llm' });

    await h.invoke(IPC.settingsUpdateLlm, {
      ...validSettings,
      cloud_api_key: '  synthetic-key  ',
      clear_cloud_api_key: false,
      evil_extra: 'ignored',
    });
    const updateCall = h.calls.at(-1);
    expect(updateCall).toMatchObject({ method: 'PUT', path: '/api/v1/settings/llm' });
    const body = updateCall?.opts.body as Record<string, unknown>;
    expect(body).toEqual({
      ...validSettings,
      clear_cloud_api_key: false,
      cloud_api_key: 'synthetic-key',
    });
    expect(body).not.toHaveProperty('evil_extra');

    await h.invoke(IPC.settingsTestLlm, {
      target: 'local',
      base_url: validSettings.local_base_url,
      model: validSettings.local_model,
    });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/settings/llm/test',
      opts: { timeoutMs: 20000, body: { target: 'local', base_url: validSettings.local_base_url, model: validSettings.local_model } },
    });
    h.registration.dispose();
  });

  it('validates career analysis inputs and maps to fixed backend routes', async () => {
    const h = createHarness();
    await expectInvalid(h, IPC.careerMatch, { job_id: '../secret' });
    await expectInvalid(h, IPC.careerMatch, { task_id: 'task bad' });
    await expectInvalid(h, IPC.careerMatch, { jd_text: '' });
    await expectInvalid(h, IPC.careerMatch, { jd_text: 'x'.repeat(6001) });
    await expectInvalid(h, IPC.careerOptimizeResume, { job_id: 'a/b' });
    await expectInvalid(h, IPC.careerJobRecommendations, { limit: 21 });
    expect(h.calls).toHaveLength(0);

    await h.invoke(IPC.careerMatch, { job_id: 'job-1', jd_text: '熟悉 Python', evil: 'ignored' });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/career/match',
      opts: { body: { job_id: 'job-1', jd_text: '熟悉 Python' } },
    });
    const matchBody = h.calls.at(-1)?.opts.body as Record<string, unknown>;
    expect(matchBody).not.toHaveProperty('evil');

    await h.invoke(IPC.careerOptimizeResume, { task_id: 'task-1' });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/career/resume-optimization',
      opts: { body: { task_id: 'task-1' } },
    });

    await h.invoke(IPC.careerJobRecommendations, { limit: 5 });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/career/job-recommendations',
      opts: { query: { limit: 5 } },
    });
    h.registration.dispose();
  });

  it('validates job-discovery search inputs and maps to fixed backend routes', async () => {
    const h = createHarness();
    for (const bad of [
      null,
      undefined,
      [],
      {},
      { keyword: '', city: '' },
      { keyword: '   ', city: '  ' },
      { keyword: 'x'.repeat(61) },
      { keyword: '后端', city: 'y'.repeat(41) },
      { keyword: 123 },
      { keyword: '后端', source_ids: 'mock-ats' },
      { keyword: '后端', source_ids: [] },
      { keyword: '后端', source_ids: Array.from({ length: 21 }, (_, i) => `src-${i}`) },
      { keyword: '后端', source_ids: ['../evil'] },
      { keyword: '后端', source_ids: ['UPPER'] },
      { keyword: '后端', source_ids: ['mock-ats', 'mock-ats'] },
      { keyword: '后端', source_ids: [123] },
      { keyword: '后端', limit: 0 },
      { keyword: '后端', limit: 201 },
      { keyword: '后端', limit: 1.5 },
      { keyword: '后端', limit: '10' },
    ]) {
      await expectInvalid(h, IPC.discoverySearch, bad);
    }
    for (const bad of [
      { limit: 0 },
      { limit: 201 },
      { limit: 1.5 },
      { limit: '10' },
      'not-an-object',
    ]) {
      await expectInvalid(h, IPC.discoveryListJobs, bad);
    }
    expect(h.calls).toHaveLength(0);

    await h.invoke(IPC.discoveryListSources);
    expect(h.calls.at(-1)).toMatchObject({ method: 'GET', path: '/api/v1/discovery/sources' });

    await h.invoke(IPC.discoveryListJobs, { limit: 30, evil_extra: 'x' });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/discovery/jobs',
      opts: { query: { limit: 30 } },
    });

    await h.invoke(IPC.discoverySearch, {
      keyword: '  后端  ',
      city: ' 深圳 ',
      source_ids: ['mock-ats', 'boss'],
      limit: 25,
      evil_extra: 'x',
    });
    const searchCall = h.calls.at(-1);
    expect(searchCall).toMatchObject({
      method: 'POST',
      path: '/api/v1/discovery/search',
      opts: {
        timeoutMs: 120000,
        body: {
          keyword: '后端',
          city: '深圳',
          source_ids: ['mock-ats', 'boss'],
          limit: 25,
        },
      },
    });
    expect(JSON.stringify(searchCall)).not.toContain('evil_extra');

    // Maximum allowed limit (200) is accepted.
    await h.invoke(IPC.discoverySearch, { keyword: '后端', limit: 200 });
    expect(h.calls.at(-1)).toMatchObject({
      opts: { body: { keyword: '后端', limit: 200 } },
    });

    // Keyword-only and city-only searches are valid (empty optional fields allowed).
    await h.invoke(IPC.discoverySearch, { keyword: '后端' });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/discovery/search',
      opts: { body: { keyword: '后端', city: '' } },
    });
    await h.invoke(IPC.discoverySearch, { city: '深圳', limit: 12 });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/discovery/search',
      opts: { body: { keyword: '', city: '深圳', limit: 12 } },
    });
    h.registration.dispose();
  });

  it('validates external links strictly and allows loopback only in local-mock mode', async () => {
    const opened: string[] = [];
    const local = createHarness(undefined, undefined, undefined, {
      openExternal: (url) => {
        opened.push(url);
      },
    });
    for (const bad of [
      null,
      undefined,
      123,
      'short',
      'ftp://example.com/jobs/1',
      'javascript:alert(1)',
      'file:///C:/Windows/win.ini',
      'https://user:pass@example.com/jobs/1',
      `https://example.com/${'a'.repeat(2100)}`,
      'data:text/html,<script>alert(1)</script>',
      'https://example.com/evil\nhttps://other.example',
    ]) {
      await expectInvalid(local, IPC.shellOpenExternal, bad);
    }
    expect(opened).toHaveLength(0);

    // Local-mock mode permits loopback mock job links only.
    const mockLink = 'http://127.0.0.1:18080/discovery/jobs/mock-backend';
    const mockRes = await local.invoke(IPC.shellOpenExternal, mockLink);
    expect(mockRes).toMatchObject({
      ok: true,
      status: 200,
      data: { url: mockLink, opened: true },
    });
    expect(opened).toEqual([mockLink]);

    const prodOpened: string[] = [];
    const prod = createHarness(undefined, undefined, undefined, {
      mode: 'production',
      openExternal: (url) => {
        prodOpened.push(url);
      },
    });
    for (const privateUrl of [
      'http://localhost:18080/discovery/jobs/1',
      'http://127.0.0.1:18080/discovery/jobs/1',
      'http://10.0.0.5/jobs/1',
      'http://172.16.3.4/jobs/1',
      'http://192.168.1.10/jobs/1',
      'http://169.254.169.254/latest/meta-data',
      'http://[::1]:8080/jobs/1',
    ]) {
      await expectInvalid(prod, IPC.shellOpenExternal, privateUrl);
    }
    await prod.invoke(IPC.shellOpenExternal, 'https://careers.example.com/jobs/1001');
    expect(prodOpened).toEqual(['https://careers.example.com/jobs/1001']);
    const res = await prod.invoke(IPC.shellOpenExternal, 'https://careers.example.com/jobs/1001');
    expect(res).toMatchObject({
      ok: true,
      data: { url: 'https://careers.example.com/jobs/1001', opened: true },
    });
    local.registration.dispose();
    prod.registration.dispose();
  });

  it('wraps unexpected client failures without leaking tokens or raw errors', async () => {
    const h = createHarness(async () => {
      throw new Error('Authorization: Bearer super-secret-session-token');
    });
    const res = await h.invoke(IPC.health);
    expect(res.ok).toBe(false);
    expect(res.error?.code).toBe('BRIDGE_ERROR');
    const serialized = JSON.stringify(res);
    expect(serialized).not.toContain('super-secret-session-token');
    expect(serialized).not.toContain('Bearer');
    h.registration.dispose();
  });
});

describe('IPC maintenance: backups, diagnostics and cleanup', () => {
  it('rejects malformed backup ids before touching the filesystem', async () => {
    const tmp = await mkdtemp(path.join(os.tmpdir(), 'ag-maint-'));
    const h = createHarness(undefined, undefined, undefined, {
      appDataDir: tmp,
      dialog: {
        saveFile: async () => null,
        openFile: async () => null,
      },
    });
    for (const bad of ['../business.sqlite', 'applyagent-backup-x.zip', 'evil.zip', '', 123, null]) {
      await expectInvalid(h, IPC.dataExportBackup, bad);
    }
    expect(h.calls).toHaveLength(0);
    await h.invoke(IPC.dataListBackups);
    expect(h.calls.at(-1)).toMatchObject({ method: 'GET', path: '/api/v1/maintenance/backups' });
    await h.invoke(IPC.dataCreateBackup);
    expect(h.calls.at(-1)).toMatchObject({ method: 'POST', path: '/api/v1/maintenance/backups' });
    await h.invoke(IPC.dataClearBrowserProfiles);
    expect(h.calls.at(-1)).toMatchObject({
      method: 'POST',
      path: '/api/v1/maintenance/clear-browser-profiles',
    });
    h.registration.dispose();
  });

  it('copies backup exports to the chosen path and handles cancel', async () => {
    const tmp = await mkdtemp(path.join(os.tmpdir(), 'ag-maint-'));
    const backupsDir = path.join(tmp, 'backups');
    await mkdir(backupsDir, { recursive: true });
    const backupId = 'applyagent-backup-20261218-120000.zip';
    await writeFile(path.join(backupsDir, backupId), 'zip-bytes');
    const outPath = path.join(tmp, 'exported.zip');
    const h = createHarness(undefined, undefined, undefined, {
      appDataDir: tmp,
      dialog: {
        saveFile: async () => outPath,
        openFile: async () => null,
      },
    });
    const res = await h.invoke(IPC.dataExportBackup, backupId);
    expect(res).toMatchObject({
      ok: true,
      data: { saved: true, cancelled: false, file_name: 'exported.zip' },
    });
    expect(await readFile(outPath, 'utf-8')).toBe('zip-bytes');

    const cancelled = createHarness(undefined, undefined, undefined, {
      appDataDir: tmp,
      dialog: {
        saveFile: async () => null,
        openFile: async () => null,
      },
    });
    const cancelRes = await cancelled.invoke(IPC.dataExportBackup, backupId);
    expect(cancelRes).toMatchObject({
      ok: true,
      data: { saved: false, cancelled: true, file_name: null },
    });
    h.registration.dispose();
    cancelled.registration.dispose();
  });

  it('stages a selected restore file, calls the restore route and cleans staging', async () => {
    const tmp = await mkdtemp(path.join(os.tmpdir(), 'ag-maint-'));
    const selected = path.join(tmp, 'chosen-backup.zip');
    await writeFile(selected, 'backup-bytes');
    let stagedNameSeen = '';
    const h = createHarness(
      async (method, route, opts) => {
        if (route === '/api/v1/maintenance/restore') {
          const body = (opts?.body ?? {}) as Record<string, unknown>;
          stagedNameSeen = String(body.staged_name ?? '');
          const incomingFiles = await readdir(path.join(tmp, 'incoming'));
          expect(incomingFiles).toContain(stagedNameSeen);
        }
        return {
          ok: true,
          status: 200,
          data: { path: route, method, restored: true, needs_restart: true },
        };
      },
      undefined,
      undefined,
      {
        appDataDir: tmp,
        dialog: {
          saveFile: async () => null,
          openFile: async () => selected,
        },
      },
    );
    const res = await h.invoke(IPC.dataRestoreBackup);
    expect(res).toMatchObject({
      ok: true,
      data: { restored: true, needs_restart: true },
    });
    expect(stagedNameSeen).toMatch(/^restore-[a-f0-9]{12}\.zip$/);
    expect(await readdir(path.join(tmp, 'incoming'))).toEqual([]);
    h.registration.dispose();
  });

  it('exports diagnostics with environment, report and redacted runtime logs', async () => {
    const tmp = await mkdtemp(path.join(os.tmpdir(), 'ag-maint-'));
    const outPath = path.join(tmp, 'diag.json');
    const h = createHarness(
      async () => ({
        ok: true,
        status: 200,
        data: { app_version: '0.4.0', table_counts: { tasks: 2 } },
      }),
      undefined,
      undefined,
      {
        appDataDir: tmp,
        recentLogs: () => ['[applyagent] backend ready'],
        dialog: {
          saveFile: async () => outPath,
          openFile: async () => null,
        },
      },
    );
    const res = await h.invoke(IPC.dataExportDiagnostics);
    expect(res).toMatchObject({
      ok: true,
      data: { saved: true, file_name: 'diag.json' },
    });
    expect(h.calls.at(-1)).toMatchObject({
      method: 'GET',
      path: '/api/v1/maintenance/diagnostics',
    });
    const saved = JSON.parse(await readFile(outPath, 'utf-8')) as {
      report: Record<string, unknown>;
      runtime_logs: string[];
      environment: Record<string, unknown>;
    };
    expect(saved.report.table_counts).toEqual({ tasks: 2 });
    expect(saved.runtime_logs).toEqual(['[applyagent] backend ready']);
    expect(saved.environment.mode).toBe('local-mock');
    h.registration.dispose();
  });
});
