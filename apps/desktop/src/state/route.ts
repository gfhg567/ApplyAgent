import { useMemo, useSyncExternalStore } from 'react';

export type PageKey =
  | 'workbench'
  | 'chat'
  | 'discovery'
  | 'import-jobs'
  | 'tasks'
  | 'lists'
  | 'human'
  | 'resumes'
  | 'profile'
  | 'memories'
  | 'companies'
  | 'applications'
  | 'settings';

export interface AppRoute {
  page: PageKey;
  taskId: string | null;
}

const PAGE_KEYS: PageKey[] = [
  'workbench',
  'chat',
  'discovery',
  'import-jobs',
  'tasks',
  'lists',
  'human',
  'resumes',
  'profile',
  'memories',
  'companies',
  'applications',
  'settings',
];

export function parseHash(hash: string): AppRoute {
  const clean = hash.replace(/^#\/?/, '');
  const segments = clean.split('/').filter(Boolean);
  if (segments.length === 0) return { page: 'workbench', taskId: null };
  if (segments[0] === 'career') return { page: 'workbench', taskId: null };
  if (segments[0] === 'tasks') {
    return { page: 'tasks', taskId: segments[1] ?? null };
  }
  if ((PAGE_KEYS as string[]).includes(segments[0])) {
    return { page: segments[0] as PageKey, taskId: null };
  }
  return { page: 'workbench', taskId: null };
}

function subscribeHash(onChange: () => void): () => void {
  window.addEventListener('hashchange', onChange);
  return () => window.removeEventListener('hashchange', onChange);
}

export function navigate(path: string): void {
  const normalized = path.startsWith('#') ? path : `#/${path.replace(/^\/+/, '')}`;
  if (window.location.hash === normalized) {
    window.dispatchEvent(new HashChangeEvent('hashchange'));
    return;
  }
  window.location.hash = normalized;
}

export function useAppRoute(): AppRoute {
  const hash = useSyncExternalStore(
    subscribeHash,
    () => window.location.hash,
    () => '',
  );
  return useMemo(() => parseHash(hash), [hash]);
}
