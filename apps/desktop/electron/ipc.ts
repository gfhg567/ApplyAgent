/**
 * Whitelisted business-level IPC handlers (ADR-009).
 *
 * Every channel maps to one fixed backend route; there is no generic proxy handler.
 * All renderer-provided arguments are validated before touching the backend.
 */

import { copyFile, mkdir, stat, unlink, writeFile } from 'node:fs/promises';
import { randomBytes } from 'node:crypto';
import path from 'node:path';
import type { BrowserWindow, IpcMain } from 'electron';
import {
  IPC,
  type ApiResult,
  type AppEnvironment,
  type FileExportResult,
  type TaskSummary,
} from '../shared/protocol';
import type { BackendClient } from './backendClient';
import { TaskEventStreamManager } from './streamManager';
import * as V from './validation';

export interface MaintenanceDialog {
  saveFile(
    defaultFileName: string,
    filters?: Array<{ name: string; extensions: string[] }>,
  ): Promise<string | null>;
  openFile(filters?: Array<{ name: string; extensions: string[] }>): Promise<string | null>;
}

export interface IpcDeps {
  ipcMain: IpcMain;
  client: BackendClient;
  env: AppEnvironment;
  maxUploadBytes: number;
  getWindow: () => BrowserWindow | null;
  /** Main-process notification hook when a task waits for human login/captcha takeover. */
  onTakeoverRequired?: (taskId: string, kind: 'login' | 'captcha') => void;
  /** Main-process notification hook for any task attention event (missing info / review / failure). */
  onTaskAttention?: (taskId: string) => void;
  /** Main-process shell opener for validated external job links (injected for tests). */
  openExternal?: (url: string) => Promise<void> | void;
  /** Local app-data directory used by backup export/restore helpers. */
  appDataDir?: string;
  /** Native save/open dialogs (injected for tests). */
  dialog?: MaintenanceDialog;
  /** Redacted runtime log tail included in exported diagnostics. */
  recentLogs?: () => string[];
  /** Restart the desktop app after a backup restore (injected for tests). */
  relaunch?: () => Promise<void> | void;
}

export interface IpcRegistration {
  streams: TaskEventStreamManager;
  dispose(): void;
}

function fail<T>(code: string, message: string): ApiResult<T> {
  return {
    ok: false,
    status: 0,
    error: { code, message, retryable: false, trace_id: 'bridge' },
  };
}

async function wrap<T>(fn: () => Promise<ApiResult<T>>): Promise<ApiResult<T>> {
  try {
    return await fn();
  } catch (exc) {
    if (exc instanceof V.BridgeValidationError) {
      return fail<T>('INVALID_INPUT', exc.message);
    }
    void exc;
    return fail<T>('BRIDGE_ERROR', '本地桥接调用失败');
  }
}

function pathId(id: string): string {
  return encodeURIComponent(id);
}

function parseLimit(raw: unknown, max = 100): number | undefined {
  return V.optionalInt(raw, 'limit', { min: 1, max });
}

const MAX_REVISION = 1_000_000_000;
const BACKUP_ID_RE = /^applyagent-backup-\d{8}-\d{6}(?:-[a-z0-9]{4})?\.zip$/;
const MAX_RESTORE_BYTES = 200 * 1024 * 1024;

function parseExpectedRevision(raw: unknown): number {
  const rec = V.assertRecord(raw, 'control input');
  return V.assertInt(rec.expected_revision, 'expected_revision', { min: 0, max: MAX_REVISION });
}

const PROFILE_NAME_RE = /^[a-z0-9][a-z0-9-]{0,31}$/;

function parseOptionalProfile(raw: unknown): string | undefined {
  if (raw === undefined || raw === null) return undefined;
  const value = V.assertString(raw, 'profile', { min: 1, max: 32 });
  if (!PROFILE_NAME_RE.test(value)) {
    throw new V.BridgeValidationError('profile must be lowercase letters, digits or "-"');
  }
  return value;
}

function parseTaskCreate(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'task input');
  let confirmDuplicate = false;
  if (r.confirm_duplicate !== undefined && r.confirm_duplicate !== null) {
    confirmDuplicate = V.assertBoolean(r.confirm_duplicate, 'confirm_duplicate');
  }
  const out: Record<string, unknown> = {
    apply_url: V.assertString(r.apply_url, 'apply_url', { min: 8, max: 2048 }),
    company_name: V.optionalString(r.company_name, 'company_name', { max: 200 }) ?? '未知企业',
    title: V.optionalString(r.title, 'title', { max: 200 }) ?? '校招岗位',
    form_type: V.optionalEnum(r.form_type, 'form_type', V.FORM_TYPES) ?? 'standard',
    confirm_duplicate: confirmDuplicate,
  };
  if (r.resume_version_id !== undefined && r.resume_version_id !== null) {
    out.resume_version_id = V.assertId(r.resume_version_id, 'resume_version_id');
  }
  const appKey = V.optionalString(r.application_key, 'application_key', { max: 120 });
  if (appKey) out.application_key = appKey;
  if (r.company_id !== undefined && r.company_id !== null) {
    out.company_id = V.assertId(r.company_id, 'company_id');
  }
  const externalId = V.optionalString(r.external_id, 'external_id', { max: 120 });
  if (externalId) out.external_id = externalId;
  const batch = V.optionalString(r.batch_name, 'batch_name', { max: 120 });
  if (batch) out.batch_name = batch;
  if (r.site_authorized !== undefined && r.site_authorized !== null) {
    out.site_authorized = V.assertBoolean(r.site_authorized, 'site_authorized');
  }
  return out;
}

const MAX_APPLICATION_LIST_ITEMS = 100;

function parseApplicationListItemCreate(raw: unknown, index: number): Record<string, unknown> {
  const r = V.assertRecord(raw, `items[${index}]`);
  let confirmDuplicate = false;
  if (r.confirm_duplicate !== undefined && r.confirm_duplicate !== null) {
    confirmDuplicate = V.assertBoolean(r.confirm_duplicate, 'confirm_duplicate');
  }
  let resumeVersionId: string | null = null;
  if (r.resume_version_id !== undefined && r.resume_version_id !== null) {
    resumeVersionId = V.assertId(r.resume_version_id, 'resume_version_id');
  }
  return {
    apply_url: V.assertString(r.apply_url, 'apply_url', { min: 8, max: 2048 }),
    company_name: V.optionalString(r.company_name, 'company_name', { max: 200 }) ?? null,
    title: V.optionalString(r.title, 'title', { max: 200 }) ?? null,
    resume_version_id: resumeVersionId,
    batch_name: V.optionalString(r.batch_name, 'batch_name', { max: 120 }) ?? null,
    external_id: V.optionalString(r.external_id, 'external_id', { max: 120 }) ?? null,
    confirm_duplicate: confirmDuplicate,
  };
}

function parseApplicationListCreate(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'application list input');
  const name = V.optionalString(r.name, 'name', { max: 100 }) ?? null;
  const rawItems = r.items;
  if (!Array.isArray(rawItems)) {
    throw new V.BridgeValidationError('items must be an array');
  }
  if (rawItems.length < 1 || rawItems.length > MAX_APPLICATION_LIST_ITEMS) {
    throw new V.BridgeValidationError('items length out of range');
  }
  return {
    name,
    site_authorized: V.assertBoolean(r.site_authorized, 'site_authorized'),
    auto_start: V.assertBoolean(r.auto_start, 'auto_start'),
    items: rawItems.map((entry, index) => parseApplicationListItemCreate(entry, index)),
  };
}

function parseApplicationListAppend(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'application list append input');
  const rawItems = r.items;
  if (!Array.isArray(rawItems)) {
    throw new V.BridgeValidationError('items must be an array');
  }
  if (rawItems.length < 1 || rawItems.length > MAX_APPLICATION_LIST_ITEMS) {
    throw new V.BridgeValidationError('items length out of range');
  }
  return {
    expected_revision: V.assertInt(r.expected_revision, 'expected_revision', {
      min: 0,
      max: MAX_REVISION,
    }),
    site_authorized: V.assertBoolean(r.site_authorized, 'site_authorized'),
    auto_start: V.assertBoolean(r.auto_start, 'auto_start'),
    items: rawItems.map((entry, index) => parseApplicationListItemCreate(entry, index)),
  };
}

function parseApplicationListItemIds(raw: unknown): string[] {
  if (!Array.isArray(raw)) {
    throw new V.BridgeValidationError('item_ids must be an array');
  }
  if (raw.length < 1 || raw.length > MAX_APPLICATION_LIST_ITEMS) {
    throw new V.BridgeValidationError('item_ids length out of range');
  }
  const ids = raw.map((itemId) => V.assertId(itemId, 'item_id'));
  if (new Set(ids).size !== ids.length) {
    throw new V.BridgeValidationError('item_ids must not contain duplicates');
  }
  return ids;
}

function parseApplicationListReorder(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'reorder input');
  return {
    expected_revision: V.assertInt(r.expected_revision, 'expected_revision', {
      min: 0,
      max: MAX_REVISION,
    }),
    item_ids: parseApplicationListItemIds(r.item_ids),
  };
}

function parseVerificationCodeInput(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'verification code input');
  const code = V.assertString(r.code, 'code', { min: 4, max: 8 }).trim();
  if (!/^[A-Za-z0-9]{4,8}$/.test(code)) {
    throw new V.BridgeValidationError('code must be 4-8 letters or digits');
  }
  const out: Record<string, unknown> = {
    code,
    expected_revision: V.assertInt(r.expected_revision, 'expected_revision', {
      min: 0,
      max: MAX_REVISION,
    }),
  };
  if (r.request_id !== undefined && r.request_id !== null) {
    out.request_id = V.assertId(r.request_id, 'request_id');
  }
  return out;
}

function parseSendVerificationCodeInput(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'send verification code input');
  const out: Record<string, unknown> = {};
  if (r.request_id !== undefined && r.request_id !== null) {
    out.request_id = V.assertId(r.request_id, 'request_id');
  }
  if (r.expected_revision !== undefined && r.expected_revision !== null) {
    out.expected_revision = V.assertInt(r.expected_revision, 'expected_revision', {
      min: 0,
      max: MAX_REVISION,
    });
  }
  return out;
}

function parseChatSend(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'chat message');
  const out: Record<string, unknown> = {
    content: V.assertString(r.content, 'content', { min: 1, max: 4000 }),
  };
  if (r.conversation_id !== undefined && r.conversation_id !== null) {
    out.conversation_id = V.assertId(r.conversation_id, 'conversation_id');
  }
  if (r.task_id !== undefined && r.task_id !== null) {
    out.task_id = V.assertId(r.task_id, 'task_id');
  }
  return out;
}

function parseCareerAnalysis(raw: unknown): Record<string, unknown> {
  const r = raw === undefined || raw === null ? {} : V.assertRecord(raw, 'career analysis');
  const out: Record<string, unknown> = {};
  if (r.job_id !== undefined && r.job_id !== null) {
    out.job_id = V.assertId(r.job_id, 'job_id');
  }
  if (r.task_id !== undefined && r.task_id !== null) {
    out.task_id = V.assertId(r.task_id, 'task_id');
  }
  if (r.jd_text !== undefined && r.jd_text !== null) {
    out.jd_text = V.assertString(r.jd_text, 'jd_text', { min: 1, max: 6000 });
  }
  return out;
}

const DISCOVERY_SOURCE_ID_RE = /^[a-z0-9][a-z0-9-]{0,31}$/;

function parseDiscoverySearch(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'discovery search');
  const keyword = (
    r.keyword === undefined || r.keyword === null
      ? ''
      : V.assertString(r.keyword, 'keyword', { min: 0, max: 60 })
  ).trim();
  const city = (
    r.city === undefined || r.city === null
      ? ''
      : V.assertString(r.city, 'city', { min: 0, max: 40 })
  ).trim();
  if (!keyword && !city) {
    throw new V.BridgeValidationError('keyword or city is required');
  }
  const out: Record<string, unknown> = { keyword, city };
  if (r.source_ids !== undefined && r.source_ids !== null) {
    if (!Array.isArray(r.source_ids)) {
      throw new V.BridgeValidationError('source_ids must be an array');
    }
    if (r.source_ids.length < 1 || r.source_ids.length > 20) {
      throw new V.BridgeValidationError('source_ids length out of range');
    }
    const ids: string[] = [];
    for (const entry of r.source_ids) {
      const id = V.assertString(entry, 'source_id', { min: 1, max: 32 });
      if (!DISCOVERY_SOURCE_ID_RE.test(id)) {
        throw new V.BridgeValidationError('source_id has an invalid format');
      }
      if (ids.includes(id)) {
        throw new V.BridgeValidationError('source_ids must not contain duplicates');
      }
      ids.push(id);
    }
    out.source_ids = ids;
  }
  const limit = V.optionalInt(r.limit, 'limit', { min: 1, max: 200 });
  if (limit !== undefined) out.limit = limit;
  return out;
}

const PRIVATE_HOST_RE = /^(localhost|localhost\.localdomain|.*\.local)$/i;

function isPrivateOrLoopbackHost(hostname: string): boolean {
  const host = hostname.replace(/^\[|\]$/g, '').toLowerCase();
  if (!host) return true;
  if (PRIVATE_HOST_RE.test(host)) return true;
  if (host === '::1' || host === '0.0.0.0') return true;
  const v4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!v4) return host.includes(':');
  const octets = v4.slice(1).map(Number);
  if (octets.some((n) => n > 255)) return true;
  const [a, b] = octets;
  return (
    a === 0 ||
    a === 10 ||
    a === 127 ||
    (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && b === 168) ||
    (a === 100 && b >= 64 && b <= 127)
  );
}

function parseExternalUrl(raw: unknown, allowLoopback: boolean): string {
  const value = V.assertString(raw, 'url', { min: 8, max: 2048 }).trim();
  if (/[\u0000-\u001f\u007f\s]/.test(value)) {
    throw new V.BridgeValidationError('url contains whitespace or control characters');
  }
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new V.BridgeValidationError('url is invalid');
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    throw new V.BridgeValidationError('only http/https links are allowed');
  }
  if (url.username || url.password) {
    throw new V.BridgeValidationError('url must not contain credentials');
  }
  if (!allowLoopback && isPrivateOrLoopbackHost(url.hostname)) {
    throw new V.BridgeValidationError('local/private links are not allowed');
  }
  return url.toString();
}

const SITE_ORIGIN_RE = /^https:\/\/[A-Za-z0-9.\-:\[\]]{1,253}$/;

function parseSiteOrigin(raw: unknown): string {
  const value = V.assertString(raw, 'origin', { min: 8, max: 300 });
  if (!SITE_ORIGIN_RE.test(value)) {
    throw new V.BridgeValidationError('origin must be a canonical https origin');
  }
  return value;
}

function parseHumanAnswer(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'answer input');
  const out: Record<string, unknown> = {
    request_id: V.assertString(r.request_id, 'request_id', { max: 120 }),
    answer: V.assertString(r.answer, 'answer', { min: 1, max: 4000 }),
    remember_scope: V.optionalEnum(r.remember_scope, 'remember_scope', V.REMEMBER_SCOPES) ?? 'task_only',
    sensitivity: V.optionalEnum(r.sensitivity, 'sensitivity', V.SENSITIVITY_LEVELS) ?? 'public',
    expected_revision: V.assertInt(r.expected_revision, 'expected_revision', {
      min: 0,
      max: MAX_REVISION,
    }),
  };
  const expiresAt = V.optionalString(r.expires_at, 'expires_at', { max: 40 });
  if (expiresAt) out.expires_at = expiresAt;
  return out;
}

function parseLlmSettingsUpdate(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'llm settings');
  const out: Record<string, unknown> = {
    mode: V.assertEnum(r.mode, 'mode', V.LLM_MODES),
    local_base_url: V.assertString(r.local_base_url, 'local_base_url', { min: 8, max: 512 }),
    local_model: V.assertString(r.local_model, 'local_model', { min: 1, max: 128 }),
    cloud_base_url: V.assertString(r.cloud_base_url, 'cloud_base_url', { min: 8, max: 512 }),
    cloud_model: V.assertString(r.cloud_model, 'cloud_model', { min: 1, max: 128 }),
    clear_cloud_api_key:
      r.clear_cloud_api_key === undefined
        ? false
        : V.assertBoolean(r.clear_cloud_api_key, 'clear_cloud_api_key'),
  };
  if (r.cloud_api_key !== undefined && r.cloud_api_key !== null) {
    const key = V.assertString(r.cloud_api_key, 'cloud_api_key', { max: 512 }).trim();
    if (key) out.cloud_api_key = key;
  }
  return out;
}

function parseLlmTestInput(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'llm test input');
  const out: Record<string, unknown> = {
    target: V.assertEnum(r.target, 'target', V.LLM_TARGETS),
    base_url: V.assertString(r.base_url, 'base_url', { min: 8, max: 512 }),
    model: V.assertString(r.model, 'model', { min: 1, max: 128 }),
  };
  if (r.api_key !== undefined && r.api_key !== null) {
    const key = V.assertString(r.api_key, 'api_key', { max: 512 }).trim();
    if (key) out.api_key = key;
  }
  return out;
}

function parseApproveInput(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'approve input');
  return {
    review_id: V.assertString(r.review_id, 'review_id', { max: 120 }),
    digest: V.assertString(r.digest, 'digest', { min: 8, max: 128 }),
    expected_revision: V.assertInt(r.expected_revision, 'expected_revision', {
      min: 0,
      max: MAX_REVISION,
    }),
  };
}

function parseProfilePatch(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'profile patch');
  const out: Record<string, unknown> = {
    value: V.assertString(r.value, 'value', { min: 1, max: 4000 }),
    expected_revision: V.assertInt(r.expected_revision, 'expected_revision', {
      min: 0,
      max: MAX_REVISION,
    }),
  };
  const sens = V.optionalEnum(r.sensitivity, 'sensitivity', V.SENSITIVITY_LEVELS);
  if (sens) out.sensitivity = sens;
  const expiresAt = V.optionalString(r.expires_at, 'expires_at', { max: 40 });
  if (expiresAt) out.expires_at = expiresAt;
  return out;
}

const PROFILE_KEY_RE = /^[a-z][a-z0-9_]{0,63}$/;
const PROFILE_ENTITY_RE = /^[a-z][a-z0-9_]{0,31}$/;
const DELETABLE_ENTITY_RE = /^(?:family|edu|work|proj|award|campus|paper|lang)_[0-9]{1,3}$/;

function parseDeletableEntityKey(raw: unknown): string {
  const value = V.assertString(raw, 'entityKey', { min: 1, max: 32 });
  if (!DELETABLE_ENTITY_RE.test(value)) {
    throw new V.BridgeValidationError('entityKey must be a deletable profile entry key');
  }
  return value;
}

function parseProfileUpsert(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'profile field');
  const fieldKey = V.assertString(r.field_key, 'field_key', { min: 1, max: 64 });
  if (!PROFILE_KEY_RE.test(fieldKey)) {
    throw new V.BridgeValidationError('field_key has an invalid format');
  }
  const entityKey = V.optionalString(r.entity_key, 'entity_key', { max: 32 }) ?? 'self';
  if (!PROFILE_ENTITY_RE.test(entityKey)) {
    throw new V.BridgeValidationError('entity_key has an invalid format');
  }
  const out: Record<string, unknown> = {
    field_key: fieldKey,
    entity_key: entityKey,
    value: V.assertString(r.value, 'value', { min: 1, max: 4000 }),
    sensitivity: V.optionalEnum(r.sensitivity, 'sensitivity', V.SENSITIVITY_LEVELS) ?? 'public',
  };
  const expiresAt = V.optionalString(r.expires_at, 'expires_at', { max: 40 });
  if (expiresAt) out.expires_at = expiresAt;
  return out;
}

function parseMemoryCreate(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'memory input');
  const out: Record<string, unknown> = {
    mem_key: V.assertString(r.mem_key, 'mem_key', { min: 1, max: 120 }),
    kind: V.optionalEnum(r.kind, 'kind', V.MEMORY_KINDS) ?? 'preference',
    value: V.assertString(r.value, 'value', { min: 1, max: 4000 }),
    scope_type: V.optionalEnum(r.scope_type, 'scope_type', V.REMEMBER_SCOPES) ?? 'profile',
    scope_id: V.optionalString(r.scope_id, 'scope_id', { max: 120 }) ?? 'global',
    sensitivity: V.optionalEnum(r.sensitivity, 'sensitivity', V.SENSITIVITY_LEVELS) ?? 'public',
  };
  const expiresAt = V.optionalString(r.expires_at, 'expires_at', { max: 40 });
  if (expiresAt) out.expires_at = expiresAt;
  return out;
}

function parseMemoryPatch(raw: unknown): Record<string, unknown> {
  const r = V.assertRecord(raw, 'memory patch');
  const out: Record<string, unknown> = {
    expected_revision: V.assertInt(r.expected_revision, 'expected_revision', {
      min: 1,
      max: MAX_REVISION,
    }),
  };
  const value = V.optionalString(r.value, 'value', { min: 1, max: 4000 });
  if (value !== undefined) out.value = value;
  if (r.accept_conflict !== undefined && r.accept_conflict !== null) {
    out.accept_conflict = V.assertBoolean(r.accept_conflict, 'accept_conflict');
  }
  if (r.expires_at === null) {
    out.expires_at = null;
  } else {
    const expiresAt = V.optionalString(r.expires_at, 'expires_at', { max: 40 });
    if (expiresAt !== undefined) out.expires_at = expiresAt;
  }
  if (Object.keys(out).length <= 1) {
    throw new V.BridgeValidationError('memory patch must include at least one mutable field');
  }
  return out;
}

function parseUploadFile(
  raw: unknown,
  maxUploadBytes: number,
  allowedMimes: readonly string[],
  recordLabel: string,
  errorMessage: string,
): FormData {
  const r = V.assertRecord(raw, recordLabel);
  const fileName = V.assertFileName(r.fileName);
  const mimeType = V.assertString(r.mimeType, 'mimeType', { max: 100 });
  if (!allowedMimes.includes(mimeType)) {
    throw new V.BridgeValidationError(errorMessage);
  }
  const bytes = V.assertBytes(r.bytes, maxUploadBytes);
  const form = new FormData();
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  form.append('file', new Blob([copy.buffer], { type: mimeType }), fileName);
  return form;
}

function parseUploadResume(raw: unknown, maxUploadBytes: number): FormData {
  return parseUploadFile(
    raw,
    maxUploadBytes,
    ['application/pdf'],
    'resume upload',
    '只支持 PDF 简历上传',
  );
}

function parseUploadProfilePhoto(raw: unknown, maxUploadBytes: number): FormData {
  return parseUploadFile(
    raw,
    maxUploadBytes,
    ['image/png', 'image/jpeg'],
    'profile photo upload',
    '只支持 PNG 或 JPG 证件照',
  );
}

const PROFILE_ATTACHMENT_CATEGORIES = ['transcript', 'certificate', 'portfolio', 'other'] as const;
const PROFILE_ATTACHMENT_ID_RE = /^att-[0-9a-f]{12}$/;

function parseUploadProfileAttachment(raw: unknown, maxUploadBytes: number): FormData {
  const record = V.assertRecord(raw, 'profile attachment upload');
  const category =
    V.optionalEnum(record.category, 'category', PROFILE_ATTACHMENT_CATEGORIES) ?? 'other';
  const formData = parseUploadFile(
    record,
    maxUploadBytes,
    ['application/pdf', 'image/png', 'image/jpeg', 'text/plain'],
    'profile attachment upload',
    '只支持 PDF、PNG、JPG 或 TXT 附件',
  );
  formData.append('category', category);
  return formData;
}

function parseProfileAttachmentId(raw: unknown): string {
  const id = V.assertString(raw, 'attachmentId', { min: 1, max: 64 });
  if (!PROFILE_ATTACHMENT_ID_RE.test(id)) {
    throw new V.BridgeValidationError('attachmentId has an invalid format');
  }
  return id;
}

export function registerIpcHandlers(deps: IpcDeps): IpcRegistration {
  const { ipcMain, client } = deps;
  const handled: string[] = [];

  const send = (channel: string, payload: unknown): void => {
    const win = deps.getWindow();
    if (win && !win.isDestroyed()) {
      win.webContents.send(channel, payload);
    }
  };

  const streams = new TaskEventStreamManager({
    client: { openStream: (path, opts) => client.openStream(path, opts) },
    onFrame: (subscriptionId, frame) => {
      send(IPC.eventsFrame, { subscriptionId, frame });
      if (frame.event === 'human.requested') {
        const kind = frame.data.payload.kind;
        if (kind === 'login' || kind === 'captcha') {
          deps.onTakeoverRequired?.(frame.data.task_id, kind);
        }
        deps.onTaskAttention?.(frame.data.task_id);
      } else if (
        frame.event === 'review.ready' ||
        (frame.event === 'task.state_changed' && frame.data.payload.to_state === 'failed')
      ) {
        deps.onTaskAttention?.(frame.data.task_id);
      }
    },
    onStatus: (status) => send(IPC.eventsStatus, status),
    probeTerminalState: async (taskId) => {
      const res = await client.request<TaskSummary>('GET', `/api/v1/tasks/${pathId(taskId)}`);
      return (
        res.ok && ['succeeded', 'failed', 'cancelled'].includes(res.data.state)
      );
    },
  });

  const handle = (
    channel: string,
    listener: (event: unknown, ...args: unknown[]) => unknown,
  ): void => {
    ipcMain.handle(channel, listener);
    handled.push(channel);
  };

  // --- Environment & health ---

  handle(IPC.env, () => deps.env);
  handle(IPC.health, () => wrap(() => client.request('GET', '/api/v1/health')));

  // --- Model settings ---

  handle(IPC.settingsGetLlm, () =>
    wrap(() => client.request('GET', '/api/v1/settings/llm')),
  );

  handle(IPC.settingsUpdateLlm, (_e, raw) =>
    wrap(() =>
      client.request('PUT', '/api/v1/settings/llm', {
        body: parseLlmSettingsUpdate(raw),
      }),
    ),
  );

  handle(IPC.settingsTestLlm, (_e, raw) =>
    wrap(() =>
      client.request('POST', '/api/v1/settings/llm/test', {
        body: parseLlmTestInput(raw),
        timeoutMs: 20000,
      }),
    ),
  );

  handle(IPC.sitesListAuthorized, () =>
    wrap(() => client.request('GET', '/api/v1/sites/authorized')),
  );

  handle(IPC.sitesRevokeAuthorized, (_e, rawOrigin) =>
    wrap(() => {
      const origin = parseSiteOrigin(rawOrigin);
      return client.request('POST', '/api/v1/sites/authorized/revoke', {
        body: { origin },
      });
    }),
  );

  // --- Local maintenance: diagnostics, backups, restore and browser cleanup ---

  handle(IPC.dataListBackups, () =>
    wrap(() => client.request('GET', '/api/v1/maintenance/backups')),
  );

  handle(IPC.dataCreateBackup, () =>
    wrap(() =>
      client.request('POST', '/api/v1/maintenance/backups', {
        body: {},
        timeoutMs: 60000,
      }),
    ),
  );

  handle(IPC.dataExportBackup, (_e, rawId) =>
    wrap<FileExportResult>(async () => {
      const backupId = V.assertString(rawId, 'backupId', { min: 8, max: 120 });
      if (!BACKUP_ID_RE.test(backupId)) {
        throw new V.BridgeValidationError('backupId has an invalid format');
      }
      if (!deps.appDataDir || !deps.dialog) {
        throw new Error('maintenance bridge unavailable');
      }
      const source = path.join(deps.appDataDir, 'backups', backupId);
      const info = await stat(source);
      if (!info.isFile() || info.size > MAX_RESTORE_BYTES) {
        throw new Error('backup file unavailable');
      }
      const target = await deps.dialog.saveFile(backupId, [
        { name: 'ApplyAgent 备份', extensions: ['zip'] },
      ]);
      if (!target) {
        return {
          ok: true as const,
          status: 200,
          data: { saved: false, cancelled: true, file_name: null },
        };
      }
      if (path.resolve(target) !== path.resolve(source)) {
        await copyFile(source, target);
      }
      return {
        ok: true as const,
        status: 200,
        data: { saved: true, cancelled: false, file_name: path.basename(target) },
      };
    }),
  );

  handle(IPC.dataRestoreBackup, () =>
    wrap(async () => {
      if (!deps.appDataDir || !deps.dialog) {
        throw new Error('maintenance bridge unavailable');
      }
      const selected = await deps.dialog.openFile([
        { name: 'ApplyAgent 备份', extensions: ['zip'] },
      ]);
      if (!selected) {
        return {
          ok: true as const,
          status: 200,
          data: { restored: false, cancelled: true },
        };
      }
      const info = await stat(selected);
      if (!info.isFile() || info.size <= 0 || info.size > MAX_RESTORE_BYTES) {
        throw new V.BridgeValidationError('backup file is invalid or too large');
      }
      const incomingDir = path.join(deps.appDataDir, 'incoming');
      await mkdir(incomingDir, { recursive: true });
      const stagedName = `restore-${randomBytes(6).toString('hex')}.zip`;
      const stagedPath = path.join(incomingDir, stagedName);
      await copyFile(selected, stagedPath);
      try {
        const res = await client.request('POST', '/api/v1/maintenance/restore', {
          body: { staged_name: stagedName },
          timeoutMs: 120000,
        });
        if (res.ok && deps.relaunch) {
          setTimeout(() => {
            void Promise.resolve(deps.relaunch?.()).catch(() => {});
          }, 1500);
        }
        return res;
      } finally {
        await unlink(stagedPath).catch(() => {});
      }
    }),
  );

  handle(IPC.dataExportDiagnostics, () =>
    wrap<FileExportResult>(async () => {
      if (!deps.dialog) {
        throw new Error('maintenance bridge unavailable');
      }
      const res = await client.request<Record<string, unknown>>(
        'GET',
        '/api/v1/maintenance/diagnostics',
        { timeoutMs: 30000 },
      );
      if (!res.ok) return res as ApiResult<FileExportResult>;
      const stamp = new Date().toISOString().replace(/[-:]/g, '').slice(0, 15);
      const defaultName = `applyagent-diagnostics-${stamp}.json`;
      const target = await deps.dialog.saveFile(defaultName, [
        { name: 'JSON 诊断文件', extensions: ['json'] },
      ]);
      if (!target) {
        return {
          ok: true as const,
          status: 200,
          data: { saved: false, cancelled: true, file_name: null },
        };
      }
      const payload = {
        exported_at: new Date().toISOString(),
        environment: deps.env,
        report: res.data,
        runtime_logs: deps.recentLogs ? deps.recentLogs() : [],
      };
      await writeFile(target, JSON.stringify(payload, null, 2), 'utf-8');
      return {
        ok: true as const,
        status: 200,
        data: { saved: true, cancelled: false, file_name: path.basename(target) },
      };
    }),
  );

  handle(IPC.dataClearBrowserProfiles, () =>
    wrap(() =>
      client.request('POST', '/api/v1/maintenance/clear-browser-profiles', {
        body: {},
      }),
    ),
  );

  // --- AI assistant chat ---

  handle(IPC.chatListConversations, (_e, raw) =>
    wrap(() => {
      const query: Record<string, unknown> = {};
      if (raw !== undefined && raw !== null) {
        const r = V.assertRecord(raw, 'params');
        const limit = parseLimit(r.limit);
        if (limit !== undefined) query.limit = limit;
      }
      return client.request('GET', '/api/v1/chat/conversations', { query });
    }),
  );

  handle(IPC.chatGetConversation, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'conversationId');
      return client.request('GET', `/api/v1/chat/conversations/${pathId(id)}`);
    }),
  );

  handle(IPC.chatSendMessage, (_e, rawInput) =>
    wrap(() =>
      client.request('POST', '/api/v1/chat/messages', {
        body: parseChatSend(rawInput),
        timeoutMs: 120000,
      }),
    ),
  );

  handle(IPC.chatDeleteConversation, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'conversationId');
      return client.request('DELETE', `/api/v1/chat/conversations/${pathId(id)}`);
    }),
  );

  // --- Career analysis (resume/JD match, resume optimization, job recommendations) ---

  handle(IPC.careerMatch, (_e, rawInput) =>
    wrap(() =>
      client.request('POST', '/api/v1/career/match', {
        body: parseCareerAnalysis(rawInput),
        timeoutMs: 30000,
      }),
    ),
  );

  handle(IPC.careerOptimizeResume, (_e, rawInput) =>
    wrap(() =>
      client.request('POST', '/api/v1/career/resume-optimization', {
        body: parseCareerAnalysis(rawInput),
        timeoutMs: 30000,
      }),
    ),
  );

  handle(IPC.careerJobRecommendations, (_e, raw) =>
    wrap(() => {
      const query: Record<string, unknown> = {};
      if (raw !== undefined && raw !== null) {
        const r = V.assertRecord(raw, 'params');
        const limit = parseLimit(r.limit, 20);
        if (limit !== undefined) query.limit = limit;
      }
      return client.request('GET', '/api/v1/career/job-recommendations', { query });
    }),
  );

  // --- Job discovery (找工作: read-only multi-source job search + external link opener) ---

  handle(IPC.discoveryListSources, () =>
    wrap(() => client.request('GET', '/api/v1/discovery/sources')),
  );

  handle(IPC.discoverySearch, (_e, rawInput) =>
    wrap(() =>
      client.request('POST', '/api/v1/discovery/search', {
        body: parseDiscoverySearch(rawInput),
        timeoutMs: 120000,
      }),
    ),
  );

  handle(IPC.discoveryListJobs, (_e, raw) =>
    wrap(() => {
      const query: Record<string, unknown> = {};
      if (raw !== undefined && raw !== null) {
        const r = V.assertRecord(raw, 'params');
        const limit = V.optionalInt(r.limit, 'limit', { min: 1, max: 200 });
        if (limit !== undefined) query.limit = limit;
      }
      return client.request('GET', '/api/v1/discovery/jobs', { query });
    }),
  );

  handle(IPC.discoveryImportDoc, (_e, rawInput) =>
    wrap(() => {
      const r = V.assertRecord(rawInput, 'discovery import doc');
      const url = V.assertString(r.url, 'url', { min: 8, max: 2048 }).trim();
      if (!/^https?:\/\//i.test(url)) {
        throw new V.BridgeValidationError('url must start with http:// or https://');
      }
      const keyword =
        r.keyword === undefined || r.keyword === null
          ? ''
          : V.assertString(r.keyword, 'keyword', { min: 0, max: 60 }).trim();
      const city =
        r.city === undefined || r.city === null
          ? ''
          : V.assertString(r.city, 'city', { min: 0, max: 40 }).trim();
      const limit = V.optionalInt(r.limit, 'limit', { min: 1, max: 300 }) ?? 100;
      return client.request('POST', '/api/v1/discovery/import-doc', {
        body: { url, keyword, city, limit },
        timeoutMs: 120000,
      });
    }),
  );

  handle(IPC.discoveryImportFile, (_e, rawInput) =>
    wrap(async () => {
      if (!deps.dialog) {
        throw new Error('file dialog bridge unavailable');
      }
      let keyword = '';
      let city = '';
      let limit = 100;
      if (rawInput !== undefined && rawInput !== null) {
        const r = V.assertRecord(rawInput, 'discovery import file');
        if (r.keyword !== undefined && r.keyword !== null) {
          keyword = V.assertString(r.keyword, 'keyword', { min: 0, max: 60 }).trim();
        }
        if (r.city !== undefined && r.city !== null) {
          city = V.assertString(r.city, 'city', { min: 0, max: 40 }).trim();
        }
        limit = V.optionalInt(r.limit, 'limit', { min: 1, max: 300 }) ?? 100;
      }
      const selected = await deps.dialog.openFile([
        { name: '岗位汇总文件 (Excel/CSV/Markdown)', extensions: ['xlsx', 'csv', 'tsv', 'md', 'txt', 'html', 'htm'] },
      ]);
      if (!selected) {
        return {
          ok: true as const,
          status: 200,
          data: {
            status: 'cancelled',
            message: '已取消选择文件',
            cancelled: true,
            total_found: 0,
            matched_count: 0,
            newly_imported: 0,
            skipped_existing: 0,
            referral_codes_saved: 0,
            items: [],
          },
        };
      }
      return client.request('POST', '/api/v1/discovery/import-file', {
        body: { file_path: selected, keyword, city, limit },
        timeoutMs: 120000,
      });
    }),
  );

  handle(IPC.shellOpenExternal, (_e, rawUrl) =>
    wrap(async () => {
      const url = parseExternalUrl(rawUrl, deps.env.mode === 'local-mock');
      if (!deps.openExternal) {
        throw new Error('external opener unavailable');
      }
      await deps.openExternal(url);
      return { ok: true, status: 200, data: { url, opened: true } };
    }),
  );

  // --- Companies & jobs ---

  handle(IPC.companiesList, (_e, raw) =>
    wrap(() => {
      const query: Record<string, unknown> = {};
      if (raw !== undefined && raw !== null) {
        const r = V.assertRecord(raw, 'params');
        const q = V.optionalString(r.q, 'q', { max: 120 });
        if (q) query.q = q;
        const category = V.optionalString(r.category, 'category', { max: 64 });
        if (category) query.category = category;
        const industry = V.optionalString(r.industry, 'industry', { max: 100 });
        if (industry) query.industry = industry;
        const validity = V.optionalString(r.validity_status, 'validity_status', { max: 32 });
        if (validity) query.validity_status = validity;
        const limit = parseLimit(r.limit);
        if (limit !== undefined) query.limit = limit;
        const cursor = V.optionalString(r.cursor, 'cursor', { max: 200 });
        if (cursor) query.cursor = cursor;
      }
      return client.request('GET', '/api/v1/companies', { query });
    }),
  );

  handle(IPC.companiesCreate, (_e, raw) =>
    wrap(() => {
      const r = V.assertRecord(raw, 'company input');
      const body: Record<string, unknown> = {
        name: V.assertString(r.name, 'name', { min: 1, max: 200 }),
        category: V.assertString(r.category, 'category', { min: 1, max: 64 }),
        industry: V.assertString(r.industry, 'industry', { min: 1, max: 100 }),
        career_url: V.assertString(r.career_url, 'career_url', { min: 8, max: 1024 }),
        source: V.optionalString(r.source, 'source', { max: 100 }) ?? 'desktop',
      };
      const group = V.optionalString(r.group_name, 'group_name', { max: 200 });
      if (group) body.group_name = group;
      const ats = V.optionalString(r.ats_hint, 'ats_hint', { max: 64 });
      if (ats) body.ats_hint = ats;
      return client.request('POST', '/api/v1/companies', { body });
    }),
  );

  handle(IPC.jobsList, (_e, raw) =>
    wrap(() => {
      const query: Record<string, unknown> = {};
      if (raw !== undefined && raw !== null) {
        const r = V.assertRecord(raw, 'params');
        if (r.company_id !== undefined && r.company_id !== null) {
          query.company_id = V.assertId(r.company_id, 'company_id');
        }
        const limit = parseLimit(r.limit);
        if (limit !== undefined) query.limit = limit;
        const cursor = V.optionalString(r.cursor, 'cursor', { max: 200 });
        if (cursor) query.cursor = cursor;
      }
      return client.request('GET', '/api/v1/jobs', { query });
    }),
  );

  handle(IPC.jobsImport, (_e, raw) =>
    wrap(() => {
      const r = V.assertRecord(raw, 'job import');
      const body: Record<string, unknown> = {
        company_name: V.assertString(r.company_name, 'company_name', { min: 1, max: 200 }),
        title: V.assertString(r.title, 'title', { min: 1, max: 200 }),
        apply_url: V.assertString(r.apply_url, 'apply_url', { min: 8, max: 2048 }),
        source: V.optionalString(r.source, 'source', { max: 64 }) ?? 'desktop',
      };
      if (r.company_id !== undefined && r.company_id !== null) {
        body.company_id = V.assertId(r.company_id, 'company_id');
      }
      for (const key of ['external_id', 'batch_name', 'location'] as const) {
        const val = V.optionalString(r[key], key, { max: 120 });
        if (val) body[key] = val;
      }
      return client.request('POST', '/api/v1/jobs', { body });
    }),
  );

  // --- Resumes & profile ---

  handle(IPC.resumesList, (_e, raw) =>
    wrap(() => {
      const limit = parseLimit(raw);
      return client.request('GET', '/api/v1/resumes', {
        query: limit !== undefined ? { limit } : {},
      });
    }),
  );

  handle(IPC.resumesUpload, (_e, raw) =>
    wrap(() => {
      const formData = parseUploadResume(raw, deps.maxUploadBytes);
      return client.request('POST', '/api/v1/resumes', { formData, timeoutMs: 60000 });
    }),
  );

  handle(IPC.resumesGet, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'resumeId');
      return client.request('GET', `/api/v1/resumes/${pathId(id)}`);
    }),
  );

  handle(IPC.resumesAiReparse, () =>
    wrap(() =>
      client.request('POST', '/api/v1/resumes/ai-reparse', {
        body: {},
        timeoutMs: 120000,
      }),
    ),
  );

  handle(IPC.profileConfirmRevision, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'revisionId');
      return client.request('POST', '/api/v1/profile/revisions/confirm', {
        body: { revision_id: id },
      });
    }),
  );

  handle(IPC.profileListFields, (_e, rawScope) =>
    wrap(() => {
      const scope = V.optionalString(rawScope, 'scope', { max: 64 });
      return client.request('GET', '/api/v1/profile/fields', {
        query: scope ? { scope } : {},
      });
    }),
  );

  handle(IPC.profilePatchField, (_e, rawId, rawInput) =>
    wrap(() => {
      const id = V.assertId(rawId, 'fieldId');
      return client.request('PATCH', `/api/v1/profile/fields/${pathId(id)}`, {
        body: parseProfilePatch(rawInput),
      });
    }),
  );

  handle(IPC.profileUpsertField, (_e, rawInput) =>
    wrap(() =>
      client.request('POST', '/api/v1/profile/fields', {
        body: parseProfileUpsert(rawInput),
      }),
    ),
  );

  handle(IPC.profileUploadPhoto, (_e, rawInput) =>
    wrap(() => {
      const formData = parseUploadProfilePhoto(rawInput, deps.maxUploadBytes);
      return client.request('POST', '/api/v1/profile/photo', { formData, timeoutMs: 30000 });
    }),
  );

  handle(IPC.profileDeleteEntity, (_e, rawEntityKey) =>
    wrap(() => {
      const entityKey = parseDeletableEntityKey(rawEntityKey);
      return client.request('DELETE', `/api/v1/profile/entities/${pathId(entityKey)}`);
    }),
  );

  handle(IPC.profileListAttachments, () =>
    wrap(() => client.request('GET', '/api/v1/profile/attachments')),
  );

  handle(IPC.profileUploadAttachment, (_e, rawInput) =>
    wrap(() => {
      const formData = parseUploadProfileAttachment(rawInput, deps.maxUploadBytes);
      return client.request('POST', '/api/v1/profile/attachments', {
        formData,
        timeoutMs: 30000,
      });
    }),
  );

  handle(IPC.profileDeleteAttachment, (_e, rawId) =>
    wrap(() => {
      const id = parseProfileAttachmentId(rawId);
      return client.request('DELETE', `/api/v1/profile/attachments/${pathId(id)}`);
    }),
  );

  // --- Memories ---

  handle(IPC.memoriesList, (_e, raw) =>
    wrap(() => {
      const query: Record<string, unknown> = {};
      if (raw !== undefined && raw !== null) {
        const r = V.assertRecord(raw, 'params');
        const kind = V.optionalEnum(r.kind, 'kind', V.MEMORY_KINDS);
        if (kind) query.kind = kind;
        const status = V.optionalString(r.status, 'status', { max: 32 });
        if (status) query.status = status;
        const q = V.optionalString(r.q, 'q', { max: 200 });
        if (q) query.q = q;
        const limit = parseLimit(r.limit);
        if (limit !== undefined) query.limit = limit;
        const cursor = V.optionalString(r.cursor, 'cursor', { max: 200 });
        if (cursor) query.cursor = cursor;
      }
      return client.request('GET', '/api/v1/memories', { query });
    }),
  );

  handle(IPC.memoriesCreate, (_e, raw) =>
    wrap(() => client.request('POST', '/api/v1/memories', { body: parseMemoryCreate(raw) })),
  );

  handle(IPC.memoriesGet, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'memoryId');
      return client.request('GET', `/api/v1/memories/${pathId(id)}`);
    }),
  );

  handle(IPC.memoriesPatch, (_e, rawId, rawInput) =>
    wrap(() => {
      const id = V.assertId(rawId, 'memoryId');
      return client.request('PATCH', `/api/v1/memories/${pathId(id)}`, {
        body: parseMemoryPatch(rawInput),
      });
    }),
  );

  handle(IPC.memoriesDelete, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'memoryId');
      return client.request('DELETE', `/api/v1/memories/${pathId(id)}`);
    }),
  );

  // --- Tasks ---

  handle(IPC.tasksCreate, (_e, rawInput, rawKey) =>
    wrap(() => {
      const body = parseTaskCreate(rawInput);
      const idempotencyKey = V.assertIdempotencyKey(rawKey);
      return client.request('POST', '/api/v1/tasks', { body, idempotencyKey });
    }),
  );

  handle(IPC.tasksList, (_e, raw) =>
    wrap(() => {
      const query: Record<string, unknown> = {};
      if (raw !== undefined && raw !== null) {
        const r = V.assertRecord(raw, 'params');
        const state = V.optionalEnum(r.state, 'state', V.TASK_STATES);
        if (state) query.state = state;
        const limit = parseLimit(r.limit);
        if (limit !== undefined) query.limit = limit;
        const cursor = V.optionalString(r.cursor, 'cursor', { max: 200 });
        if (cursor) query.cursor = cursor;
      }
      return client.request('GET', '/api/v1/tasks', { query });
    }),
  );

  handle(IPC.tasksHumanInbox, () =>
    wrap(() => client.request('GET', '/api/v1/human-inbox')),
  );

  handle(IPC.tasksGet, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      return client.request('GET', `/api/v1/tasks/${pathId(id)}`);
    }),
  );

  handle(IPC.tasksGetChat, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      return client.request('GET', `/api/v1/tasks/${pathId(id)}/chat`);
    }),
  );

  for (const [channel, action] of [
    [IPC.tasksStart, 'start'],
    [IPC.tasksPause, 'pause'],
    [IPC.tasksResume, 'resume'],
    [IPC.tasksCancel, 'cancel'],
    [IPC.tasksRetry, 'retry'],
  ] as const) {
    handle(channel, (_e, rawId, rawInput) =>
      wrap(() => {
        const id = V.assertId(rawId, 'taskId');
        const expected = parseExpectedRevision(rawInput);
        return client.request('POST', `/api/v1/tasks/${pathId(id)}/${action}`, {
          body: { expected_revision: expected },
        });
      }),
    );
  }

  handle(IPC.tasksVerify, (_e, rawId, rawInput) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      const r = V.assertRecord(rawInput, 'verify input');
      const expected = parseExpectedRevision(r);
      const body: Record<string, unknown> = { expected_revision: expected };
      const outcome = V.optionalEnum(r.manual_outcome, 'manual_outcome', [
        'succeeded',
        'failed',
      ] as const);
      if (outcome !== undefined) {
        body.manual_outcome = outcome;
      }
      return client.request('POST', `/api/v1/tasks/${pathId(id)}/verify`, { body });
    }),
  );

  handle(IPC.tasksListRequests, (_e, rawId, rawStatus) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      const status = V.optionalEnum(rawStatus, 'status', V.REQUEST_STATUSES);
      return client.request('GET', `/api/v1/tasks/${pathId(id)}/requests`, {
        query: status ? { status } : {},
      });
    }),
  );

  handle(IPC.tasksAnswer, (_e, rawId, rawInput, rawKey) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      const body = parseHumanAnswer(rawInput);
      const idempotencyKey = V.assertIdempotencyKey(rawKey);
      return client.request('POST', `/api/v1/tasks/${pathId(id)}/answers`, {
        body,
        idempotencyKey,
      });
    }),
  );

  handle(IPC.tasksTakeoverContinue, (_e, rawId, rawInput) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      const expected = parseExpectedRevision(rawInput);
      return client.request('POST', `/api/v1/tasks/${pathId(id)}/takeover/continue`, {
        body: { expected_revision: expected },
      });
    }),
  );

  handle(IPC.tasksSubmitVerification, (_e, rawId, rawInput) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      return client.request('POST', `/api/v1/tasks/${pathId(id)}/verification-code`, {
        body: parseVerificationCodeInput(rawInput),
      });
    }),
  );

  handle(IPC.tasksSendVerification, (_e, rawId, rawInput) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      return client.request('POST', `/api/v1/tasks/${pathId(id)}/verification-code/send`, {
        body: parseSendVerificationCodeInput(rawInput),
      });
    }),
  );

  handle(IPC.tasksTakeoverOpen, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      return client.request('POST', `/api/v1/tasks/${pathId(id)}/takeover/open`, {
        body: {},
      });
    }),
  );

  handle(IPC.takeoverClearSession, (_e, rawProfile) =>
    wrap(() => {
      const profile = parseOptionalProfile(rawProfile);
      return client.request('POST', '/api/v1/browser-profiles/clear', {
        body: profile ? { profile } : {},
      });
    }),
  );

  handle(IPC.tasksGetReview, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      return client.request('GET', `/api/v1/tasks/${pathId(id)}/review`);
    }),
  );

  handle(IPC.tasksApprove, (_e, rawId, rawInput, rawKey) =>
    wrap(() => {
      const id = V.assertId(rawId, 'taskId');
      const body = parseApproveInput(rawInput);
      const idempotencyKey = V.assertIdempotencyKey(rawKey);
      return client.request('POST', `/api/v1/tasks/${pathId(id)}/approve`, {
        body,
        idempotencyKey,
      });
    }),
  );

  handle(IPC.applicationsList, (_e, raw) =>
    wrap(() => {
      const query: Record<string, unknown> = {};
      if (raw !== undefined && raw !== null) {
        const r = V.assertRecord(raw, 'params');
        const limit = parseLimit(r.limit);
        if (limit !== undefined) query.limit = limit;
        const cursor = V.optionalString(r.cursor, 'cursor', { max: 200 });
        if (cursor) query.cursor = cursor;
      }
      return client.request('GET', '/api/v1/applications', { query });
    }),
  );

  // --- Application lists ---

  handle(IPC.applicationListsList, (_e, raw) =>
    wrap(() => {
      const query: Record<string, unknown> = {};
      if (raw !== undefined && raw !== null) {
        const r = V.assertRecord(raw, 'params');
        const limit = parseLimit(r.limit);
        if (limit !== undefined) query.limit = limit;
      }
      return client.request('GET', '/api/v1/application-lists', { query });
    }),
  );

  handle(IPC.applicationListsGet, (_e, rawId) =>
    wrap(() => {
      const id = V.assertId(rawId, 'listId');
      return client.request('GET', `/api/v1/application-lists/${pathId(id)}`);
    }),
  );

  handle(IPC.applicationListsCreate, (_e, raw) =>
    wrap(() =>
      client.request('POST', '/api/v1/application-lists', {
        body: parseApplicationListCreate(raw),
      }),
    ),
  );

  handle(IPC.applicationListsAppendItems, (_e, rawId, rawInput) =>
    wrap(() => {
      const id = V.assertId(rawId, 'listId');
      return client.request('POST', `/api/v1/application-lists/${pathId(id)}/items`, {
        body: parseApplicationListAppend(rawInput),
      });
    }),
  );

  for (const [channel, action] of [
    [IPC.applicationListsStart, 'start'],
    [IPC.applicationListsPause, 'pause'],
  ] as const) {
    handle(channel, (_e, rawId, rawInput) =>
      wrap(() => {
        const id = V.assertId(rawId, 'listId');
        const expected = parseExpectedRevision(rawInput);
        return client.request('POST', `/api/v1/application-lists/${pathId(id)}/${action}`, {
          body: { expected_revision: expected },
        });
      }),
    );
  }

  for (const [channel, action] of [
    [IPC.applicationListsSkipItem, 'skip'],
    [IPC.applicationListsRetryItem, 'retry'],
  ] as const) {
    handle(channel, (_e, rawId, rawItemId, rawInput) =>
      wrap(() => {
        const id = V.assertId(rawId, 'listId');
        const itemId = V.assertId(rawItemId, 'itemId');
        const expected = parseExpectedRevision(rawInput);
        return client.request(
          'POST',
          `/api/v1/application-lists/${pathId(id)}/items/${pathId(itemId)}/${action}`,
          { body: { expected_revision: expected } },
        );
      }),
    );
  }

  handle(IPC.applicationListsReorder, (_e, rawId, rawInput) =>
    wrap(() => {
      const id = V.assertId(rawId, 'listId');
      return client.request('PATCH', `/api/v1/application-lists/${pathId(id)}/items/reorder`, {
        body: parseApplicationListReorder(rawInput),
      });
    }),
  );

  // --- SSE subscriptions ---

  handle(IPC.eventsSubscribe, (_e, raw) =>
    wrap(async () => {
      const r = V.assertRecord(raw, 'subscription');
      const taskId = V.assertId(r.taskId, 'taskId');
      const subscriptionId = V.assertSubscriptionId(r.subscriptionId);
      let lastEventId: number | null = null;
      if (r.lastEventId !== undefined && r.lastEventId !== null) {
        lastEventId = V.assertInt(r.lastEventId, 'lastEventId', {
          min: 0,
          max: 1_000_000_000_000,
        });
      }
      streams.subscribe(taskId, subscriptionId, lastEventId);
      return { ok: true, status: 200, data: { subscriptionId } };
    }),
  );

  handle(IPC.eventsUnsubscribe, (_e, raw) => {
    try {
      const r = V.assertRecord(raw, 'unsubscribe');
      const subscriptionId = V.assertSubscriptionId(r.subscriptionId);
      streams.unsubscribe(subscriptionId);
    } catch {
      // Unsubscribe must always be safe/idempotent.
    }
    return { ok: true, status: 200, data: {} };
  });

  return {
    streams,
    dispose: () => {
      streams.closeAll();
      for (const channel of handled) {
        ipcMain.removeHandler(channel);
      }
    },
  };
}
