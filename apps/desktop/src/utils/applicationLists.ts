import type {
  ApplicationListItem,
  ApplicationListItemState,
  ApplicationListStatus,
} from '../../shared/protocol';
import { TASK_STATE_META } from './format';

export const APPLICATION_LIST_STATUS_META: Record<
  ApplicationListStatus,
  { label: string; color?: string }
> = {
  draft: { label: '草稿' },
  running: { label: '进行中', color: 'processing' },
  paused: { label: '已暂停', color: 'warning' },
  completed: { label: '已完成', color: 'success' },
};

export const APPLICATION_ITEM_STATE_META: Record<
  ApplicationListItemState,
  { label: string; color?: string }
> = {
  ...TASK_STATE_META,
  pending: { label: '待开始' },
  invalid: { label: '无法创建', color: 'error' },
};

export function listStatusLabel(status: string): string {
  return APPLICATION_LIST_STATUS_META[status as ApplicationListStatus]?.label ?? status;
}

export function listItemStateLabel(state: string): string {
  return APPLICATION_ITEM_STATE_META[state as ApplicationListItemState]?.label ?? state;
}

export const MAX_APPLY_LIST_ITEMS = 100;

const INVALID_LINK_REASON = '链接格式不正确，请填写以 http:// 或 https:// 开头的完整链接';
const HTTPS_ONLY_REASON = '真实站点模式仅支持 https:// 开头的链接';

export interface InvalidApplyUrl {
  value: string;
  reason: string;
}

export interface ParsedApplyUrls {
  urls: string[];
  invalid: InvalidApplyUrl[];
  duplicateCount: number;
  emptyLineCount: number;
}

/**
 * Splits pasted multi-line text into de-duplicated apply links.
 * Blank lines are skipped, duplicates are counted once and malformed links are reported
 * separately with a plain-Chinese reason instead of failing the whole batch.
 */
export function parseApplyUrlLines(
  raw: string,
  opts: { requireHttps?: boolean; maxItems?: number } = {},
): ParsedApplyUrls {
  const requireHttps = Boolean(opts.requireHttps);
  const maxItems = opts.maxItems ?? MAX_APPLY_LIST_ITEMS;
  const urls: string[] = [];
  const invalid: InvalidApplyUrl[] = [];
  const seen = new Set<string>();
  let duplicateCount = 0;
  let emptyLineCount = 0;

  for (const line of raw.split(/\r?\n/)) {
    const value = line.trim();
    if (!value) {
      emptyLineCount += 1;
      continue;
    }
    if (seen.has(value)) {
      duplicateCount += 1;
      continue;
    }
    seen.add(value);

    let parsed: URL;
    try {
      parsed = new URL(value);
    } catch {
      invalid.push({ value, reason: INVALID_LINK_REASON });
      continue;
    }
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      invalid.push({ value, reason: INVALID_LINK_REASON });
      continue;
    }
    if (requireHttps && parsed.protocol !== 'https:') {
      invalid.push({ value, reason: HTTPS_ONLY_REASON });
      continue;
    }
    if (urls.length >= maxItems) {
      invalid.push({ value, reason: `一次最多创建 ${maxItems} 条投递，请分批创建` });
      continue;
    }
    urls.push(value);
  }

  return { urls, invalid, duplicateCount, emptyLineCount };
}

export function safeHttpUrl(value: string | null | undefined): URL | null {
  if (!value || !value.trim()) return null;
  try {
    const url = new URL(value.trim());
    return url.protocol === 'http:' || url.protocol === 'https:' ? url : null;
  } catch {
    return null;
  }
}

export function isLoopbackHostname(hostname: string): boolean {
  const host = hostname.toLowerCase().replace(/^\[|\]$/g, '');
  return host === 'localhost' || host === '127.0.0.1' || host === '::1' || host.endsWith('.local');
}

export function canonicalOriginOf(url: URL): string {
  const port = url.port ? Number(url.port) : url.protocol === 'https:' ? 443 : 80;
  return `${url.protocol}//${url.hostname.toLowerCase()}:${port}`;
}

/** Canonical origin for a remote https link; null for loopback, http or malformed links. */
export function remoteHttpsOriginOf(value: string): string | null {
  const url = safeHttpUrl(value);
  if (!url || url.protocol !== 'https:' || isLoopbackHostname(url.hostname)) return null;
  return canonicalOriginOf(url);
}

export function collectRemoteHttpsOrigins(urls: string[]): string[] {
  const origins: string[] = [];
  for (const raw of urls) {
    const origin = remoteHttpsOriginOf(raw);
    if (origin && !origins.includes(origin)) origins.push(origin);
  }
  return origins;
}

export function findUnauthorizedOrigins(origins: string[], authorizedOrigins: string[]): string[] {
  const authorized = new Set(authorizedOrigins);
  return origins.filter((origin) => !authorized.has(origin));
}

export function urlDomainLabel(value: string): string | null {
  const url = safeHttpUrl(value);
  return url ? url.hostname.toLowerCase() : null;
}

export function itemHeadline(
  item: Pick<ApplicationListItem, 'apply_url' | 'company_name' | 'title'>,
): { title: string; company: string } {
  const title = item.title?.trim() || '未命名岗位';
  const company = item.company_name?.trim() || urlDomainLabel(item.apply_url) || '未知企业';
  return { title, company };
}

export function itemBlockReason(
  item: Pick<ApplicationListItem, 'state' | 'blocked_reason' | 'error_message'>,
): string | null {
  const blocked = item.blocked_reason?.trim();
  if (blocked) return blocked;
  if (item.state === 'invalid' || item.state === 'failed') {
    const message = item.error_message?.trim();
    if (message) return message;
  }
  if (item.state === 'invalid') return '该链接无法创建投递任务';
  return null;
}

export function sortListItems<T extends { position: number }>(items: T[]): T[] {
  return [...items].sort((a, b) => a.position - b.position);
}

export function canSkipListItem(state: ApplicationListItemState): boolean {
  return (
    state === 'pending' ||
    state === 'queued' ||
    state === 'running' ||
    state === 'waiting_human' ||
    state === 'paused' ||
    state === 'review'
  );
}

export function canRetryListItem(state: ApplicationListItemState): boolean {
  return state === 'failed' || state === 'cancelled';
}

export function moveItemIds(
  items: Array<{ item_id: string }>,
  index: number,
  direction: -1 | 1,
): string[] | null {
  const target = index + direction;
  if (index < 0 || index >= items.length || target < 0 || target >= items.length) return null;
  const ids = items.map((item) => item.item_id);
  [ids[index], ids[target]] = [ids[target], ids[index]];
  return ids;
}
