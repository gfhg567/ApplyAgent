/**
 * Pure Electron security policy helpers (S04-06).
 *
 * Kept free of Electron runtime imports so they can be unit-tested directly:
 * - strict `app://` protocol path resolution (no traversal, symlink or host abuse)
 * - CSP + hardening response headers
 * - navigation / new-window / renderer request allow-lists
 * - hardened BrowserWindow webPreferences
 */

import path from 'node:path';

export const APP_SCHEME = 'app';
export const APP_HOST = 'applyagent';
export const APP_ORIGIN = `${APP_SCHEME}://${APP_HOST}`;
export const APP_ENTRY_URL = `${APP_ORIGIN}/index.html`;

export const RENDERER_CSP =
  "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; " +
  "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'none'; " +
  "media-src 'none'; object-src 'none'; frame-src 'none'; child-src 'none'; " +
  "worker-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

export const SECURITY_HEADERS: Readonly<Record<string, string>> = {
  'Content-Security-Policy': RENDERER_CSP,
  'X-Content-Type-Options': 'nosniff',
  'X-Frame-Options': 'DENY',
  'Referrer-Policy': 'no-referrer',
  'Cross-Origin-Opener-Policy': 'same-origin',
  'Cross-Origin-Resource-Policy': 'same-origin',
  'Cache-Control': 'no-cache',
};

export const MIME_TYPES: Readonly<Record<string, string>> = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.map': 'application/json; charset=utf-8',
};

const ALLOWED_RENDERER_SCHEMES = ['app:', 'devtools:', 'data:', 'blob:', 'chrome:', 'chrome-extension:', 'about:'];

export function isPathWithin(rootDir: string, candidatePath: string): boolean {
  const root = path.resolve(rootDir);
  const candidate = path.resolve(candidatePath);
  const rel = path.relative(root, candidate);
  if (rel === '' || rel === '.') return false;
  if (rel.startsWith('..') || path.isAbsolute(rel)) return false;
  if (process.platform === 'win32') {
    // Windows paths are case-insensitive; compare normalized lower-case prefixes too.
    const lowerRoot = root.toLowerCase();
    const lowerCandidate = candidate.toLowerCase();
    const lowerRel = path.relative(lowerRoot, lowerCandidate);
    if (lowerRel.startsWith('..') || path.isAbsolute(lowerRel)) return false;
  }
  return true;
}

export interface ResolvedAppAsset {
  status: number;
  filePath: string | null;
  contentType: string | null;
}

/**
 * Resolve an `app://applyagent/...` request to a file inside the renderer bundle.
 * Rejects wrong scheme/host/port, credentials, non-GET methods, encoded traversal,
 * backslashes, hidden segments and resolved paths outside the renderer root.
 */
export function resolveAppAssetPath(
  rendererRoot: string,
  requestUrl: string,
  method = 'GET',
): ResolvedAppAsset {
  const reject = (status: number): ResolvedAppAsset => ({ status, filePath: null, contentType: null });
  if (method !== 'GET') return reject(405);

  // Reject percent-encoded dot / backslash / NUL up front: WHATWG URL parsing would
  // otherwise silently normalize encoded `..` segments before we can inspect them.
  if (/%2e|%5c|%00/i.test(requestUrl)) return reject(403);

  let url: URL;
  try {
    url = new URL(requestUrl);
  } catch {
    return reject(400);
  }
  if (url.protocol !== `${APP_SCHEME}:`) return reject(403);
  if (url.host !== APP_HOST || url.port !== '' || url.username !== '' || url.password !== '') {
    return reject(403);
  }

  let decodedPath: string;
  try {
    decodedPath = decodeURIComponent(url.pathname);
  } catch {
    return reject(400);
  }
  if (decodedPath.includes('\0') || decodedPath.includes('\\')) return reject(403);

  const rawSegments = decodedPath.split('/').filter((segment) => segment.length > 0);
  if (rawSegments.some((segment) => segment === '.' || segment === '..' || segment.startsWith('.'))) {
    return reject(403);
  }

  const segments = rawSegments.length === 0 ? ['index.html'] : rawSegments;
  const root = path.resolve(rendererRoot);
  const filePath = path.resolve(root, ...segments);
  if (!isPathWithin(root, filePath)) return reject(403);

  const ext = path.extname(filePath).toLowerCase();
  return {
    status: 200,
    filePath,
    contentType: MIME_TYPES[ext] ?? 'application/octet-stream',
  };
}

/** The renderer may only ever stay on the local SPA entry document (hash routing is not a navigation). */
export function isAllowedAppNavigation(url: string): boolean {
  return url === APP_ENTRY_URL || url.startsWith(`${APP_ENTRY_URL}#`);
}

/** Session-level request allow-list: renderer can never reach http(s)/ws(s)/file or any remote origin. */
export function isAllowedRendererRequest(url: string): boolean {
  try {
    const parsed = new URL(url);
    return ALLOWED_RENDERER_SCHEMES.includes(parsed.protocol);
  } catch {
    return false;
  }
}

export interface WebPreferencesFlags {
  preload: string;
  contextIsolation: boolean;
  sandbox: boolean;
  nodeIntegration: boolean;
  nodeIntegrationInWorker: boolean;
  nodeIntegrationInSubFrames: boolean;
  webSecurity: boolean;
  allowRunningInsecureContent: boolean;
  webviewTag: boolean;
  spellcheck: boolean;
  safeDialogs: boolean;
  navigateOnDragDrop: boolean;
  devTools: boolean;
  experimentalFeatures: boolean;
  plugins: boolean;
  enableWebSQL: boolean;
}

export function isDevToolsAllowed(isPackaged: boolean, envFlag: string | undefined): boolean {
  return !isPackaged && envFlag === '1';
}

export function buildHardenedWebPreferences(preload: string, devTools: boolean): WebPreferencesFlags {
  return {
    preload,
    contextIsolation: true,
    sandbox: true,
    nodeIntegration: false,
    nodeIntegrationInWorker: false,
    nodeIntegrationInSubFrames: false,
    webSecurity: true,
    allowRunningInsecureContent: false,
    webviewTag: false,
    spellcheck: false,
    safeDialogs: true,
    navigateOnDragDrop: false,
    devTools,
    experimentalFeatures: false,
    plugins: false,
    enableWebSQL: false,
  };
}
