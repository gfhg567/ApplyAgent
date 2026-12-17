// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  APPLICATION_ITEM_STATE_META,
  APPLICATION_LIST_STATUS_META,
  canonicalOriginOf,
  canRetryListItem,
  canSkipListItem,
  collectRemoteHttpsOrigins,
  findUnauthorizedOrigins,
  itemBlockReason,
  itemHeadline,
  listItemStateLabel,
  listStatusLabel,
  moveItemIds,
  parseApplyUrlLines,
  safeHttpUrl,
  sortListItems,
} from '../src/utils/applicationLists';

describe('parseApplyUrlLines', () => {
  it('trims lines, skips blank lines and removes duplicates in order', () => {
    const raw = [
      '',
      '  https://careers.example.com/apply/1  ',
      '   ',
      'https://careers.example.com/apply/2',
      'https://careers.example.com/apply/1',
      'https://careers.example.com/apply/2',
    ].join('\n');
    const result = parseApplyUrlLines(raw);
    expect(result.urls).toEqual([
      'https://careers.example.com/apply/1',
      'https://careers.example.com/apply/2',
    ]);
    expect(result.duplicateCount).toBe(2);
    expect(result.emptyLineCount).toBe(2);
    expect(result.invalid).toEqual([]);
  });

  it('reports malformed and non-http links without failing the valid ones', () => {
    const raw = [
      'not-a-link',
      'ftp://example.com/apply',
      'https://careers.example.com/apply/ok',
      'short',
    ].join('\r\n');
    const result = parseApplyUrlLines(raw);
    expect(result.urls).toEqual(['https://careers.example.com/apply/ok']);
    expect(result.invalid).toHaveLength(3);
    for (const entry of result.invalid) {
      expect(entry.reason).toContain('http:// 或 https://');
    }
  });

  it('enforces https-only links in real-site mode', () => {
    const raw = ['http://careers.example.com/apply/1', 'https://careers.example.com/apply/2'].join(
      '\n',
    );
    const realSite = parseApplyUrlLines(raw, { requireHttps: true });
    expect(realSite.urls).toEqual(['https://careers.example.com/apply/2']);
    expect(realSite.invalid).toEqual([
      {
        value: 'http://careers.example.com/apply/1',
        reason: '真实站点模式仅支持 https:// 开头的链接',
      },
    ]);
    const localDemo = parseApplyUrlLines(raw);
    expect(localDemo.urls).toEqual([
      'http://careers.example.com/apply/1',
      'https://careers.example.com/apply/2',
    ]);
  });

  it('caps items at maxItems and explains the overflow in plain Chinese', () => {
    const raw = [
      'https://example.com/1',
      'https://example.com/2',
      'https://example.com/3',
    ].join('\n');
    const result = parseApplyUrlLines(raw, { maxItems: 2 });
    expect(result.urls).toEqual(['https://example.com/1', 'https://example.com/2']);
    expect(result.invalid).toEqual([
      { value: 'https://example.com/3', reason: '一次最多创建 2 条投递，请分批创建' },
    ]);
  });
});

describe('site authorization helpers', () => {
  it('collects canonical origins for remote https links only', () => {
    const origins = collectRemoteHttpsOrigins([
      'https://careers.example.com/apply/1',
      'https://careers.example.com/apply/2',
      'http://careers.example.com/apply/3',
      'https://localhost:8443/apply/4',
      'https://127.0.0.1/apply/5',
      'not-a-link',
    ]);
    expect(origins).toEqual(['https://careers.example.com:443']);
    expect(canonicalOriginOf(new URL('http://example.com/a'))).toBe('http://example.com:80');
  });

  it('finds origins that still need explicit authorization', () => {
    const origins = ['https://a.example.com:443', 'https://b.example.com:443'];
    expect(findUnauthorizedOrigins(origins, ['https://a.example.com:443'])).toEqual([
      'https://b.example.com:443',
    ]);
    expect(findUnauthorizedOrigins(origins, origins)).toEqual([]);
    expect(findUnauthorizedOrigins([], [])).toEqual([]);
  });

  it('parses only http/https urls safely', () => {
    expect(safeHttpUrl('https://example.com/a')?.hostname).toBe('example.com');
    expect(safeHttpUrl('javascript:alert(1)')).toBeNull();
    expect(safeHttpUrl('')).toBeNull();
    expect(safeHttpUrl(null)).toBeNull();
  });
});

describe('list item display helpers', () => {
  it('falls back to link domain and 未命名岗位 when names are missing', () => {
    expect(
      itemHeadline({
        apply_url: 'https://Careers.Example.com/apply/1',
        company_name: null,
        title: null,
      }),
    ).toEqual({ title: '未命名岗位', company: 'careers.example.com' });
    expect(
      itemHeadline({
        apply_url: 'https://careers.example.com/apply/1',
        company_name: ' 示例科技 ',
        title: ' 后端工程师 ',
      }),
    ).toEqual({ title: '后端工程师', company: '示例科技' });
  });

  it('prefers blocked_reason and falls back to error text for invalid items', () => {
    expect(
      itemBlockReason({
        state: 'waiting_human',
        blocked_reason: '需要你完成登录',
        error_message: null,
      }),
    ).toBe('需要你完成登录');
    expect(
      itemBlockReason({ state: 'invalid', blocked_reason: null, error_message: '链接不受支持' }),
    ).toBe('链接不受支持');
    expect(itemBlockReason({ state: 'invalid', blocked_reason: null, error_message: null })).toBe(
      '该链接无法创建投递任务',
    );
    expect(itemBlockReason({ state: 'running', blocked_reason: null, error_message: null })).toBeNull();
    expect(itemBlockReason({ state: 'failed', blocked_reason: '', error_message: '页面打不开' })).toBe(
      '页面打不开',
    );
  });

  it('exposes Chinese labels for list status and item states', () => {
    expect(APPLICATION_LIST_STATUS_META.draft.label).toBe('草稿');
    expect(listStatusLabel('running')).toBe('进行中');
    expect(listStatusLabel('paused')).toBe('已暂停');
    expect(listStatusLabel('completed')).toBe('已完成');
    expect(APPLICATION_ITEM_STATE_META.invalid.label).toBe('无法创建');
    expect(listItemStateLabel('pending')).toBe('待开始');
    expect(listItemStateLabel('waiting_human')).toBe('待人工');
    expect(listItemStateLabel('succeeded')).toBe('成功');
  });

  it('sorts items by position without mutating the input array', () => {
    const items = [
      { item_id: 'c', position: 3 },
      { item_id: 'a', position: 1 },
      { item_id: 'b', position: 2 },
    ];
    expect(sortListItems(items).map((item) => item.item_id)).toEqual(['a', 'b', 'c']);
    expect(items.map((item) => item.item_id)).toEqual(['c', 'a', 'b']);
  });
});

describe('list item action rules', () => {
  it('allows skipping only non-terminal in-progress states', () => {
    for (const state of ['pending', 'queued', 'running', 'waiting_human', 'paused', 'review'] as const) {
      expect(canSkipListItem(state), state).toBe(true);
    }
    for (const state of [
      'submitting',
      'verifying',
      'succeeded',
      'failed',
      'cancelled',
      'invalid',
    ] as const) {
      expect(canSkipListItem(state), state).toBe(false);
    }
  });

  it('allows retry only for failed or cancelled items', () => {
    expect(canRetryListItem('failed')).toBe(true);
    expect(canRetryListItem('cancelled')).toBe(true);
    for (const state of ['pending', 'queued', 'running', 'waiting_human', 'paused', 'review', 'submitting', 'verifying', 'succeeded', 'invalid'] as const) {
      expect(canRetryListItem(state), state).toBe(false);
    }
  });

  it('moves an item id up or down and rejects out-of-range moves', () => {
    const items = [{ item_id: 'a' }, { item_id: 'b' }, { item_id: 'c' }];
    expect(moveItemIds(items, 0, 1)).toEqual(['b', 'a', 'c']);
    expect(moveItemIds(items, 2, -1)).toEqual(['a', 'c', 'b']);
    expect(moveItemIds(items, 0, -1)).toBeNull();
    expect(moveItemIds(items, 2, 1)).toBeNull();
    expect(moveItemIds(items, -1, 1)).toBeNull();
    expect(moveItemIds([], 0, 1)).toBeNull();
  });
});
