// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  APP_ENTRY_URL,
  APP_ORIGIN,
  RENDERER_CSP,
  SECURITY_HEADERS,
  buildHardenedWebPreferences,
  isAllowedAppNavigation,
  isAllowedRendererRequest,
  isDevToolsAllowed,
  isPathWithin,
  resolveAppAssetPath,
} from '../electron/security';

describe('app:// protocol asset resolution', () => {
  const root = 'D:\\app\\dist';

  it('serves the SPA entry and bundled assets with strict MIME types', () => {
    const entry = resolveAppAssetPath(root, `${APP_ORIGIN}/index.html`);
    expect(entry.status).toBe(200);
    expect(entry.filePath).toMatch(/index\.html$/);
    expect(entry.contentType).toBe('text/html; charset=utf-8');

    const rootOnly = resolveAppAssetPath(root, `${APP_ORIGIN}/`);
    expect(rootOnly.status).toBe(200);
    expect(rootOnly.filePath).toMatch(/index\.html$/);

    const script = resolveAppAssetPath(root, `${APP_ORIGIN}/assets/index-abc123.js`);
    expect(script.status).toBe(200);
    expect(script.contentType).toBe('text/javascript; charset=utf-8');
    expect(script.filePath).toMatch(/assets[\\/]index-abc123\.js$/);
  });

  it('rejects traversal, hidden segments, bad hosts, schemes and methods', () => {
    const rejected = [
      ['GET', `${APP_ORIGIN}/..%2f..%2fpackage.json`],
      ['GET', `${APP_ORIGIN}/%2e%2e/%2e%2e/secret`],
      ['GET', `${APP_ORIGIN}/assets/..%5c..%5csecret.txt`],
      ['GET', `${APP_ORIGIN}/index.html%00.png`],
      ['GET', `${APP_ORIGIN}/.env`],
      ['GET', `${APP_ORIGIN}/config/.hidden`],
      ['GET', 'app://evil/index.html'],
      ['GET', 'app://applyagent:8080/index.html'],
      ['GET', 'app://user:pass@applyagent/index.html'],
      ['GET', 'file:///C:/Windows/win.ini'],
      ['POST', `${APP_ORIGIN}/index.html`],
      ['GET', 'not a url'],
    ] as const;
    for (const [method, url] of rejected) {
      const resolved = resolveAppAssetPath(root, url, method);
      expect(resolved.status, `${method} ${url}`).not.toBe(200);
      expect(resolved.filePath, `${method} ${url}`).toBeNull();
    }
    expect(resolveAppAssetPath(root, `${APP_ORIGIN}/index.html`, 'POST').status).toBe(405);
    expect(resolveAppAssetPath(root, 'not a url').status).toBe(400);
    expect(resolveAppAssetPath(root, 'file:///C:/Windows/win.ini').status).toBe(403);
  });

  it('never treats sibling prefix directories as inside the root', () => {
    expect(isPathWithin(root, 'D:\\app\\dist\\index.html')).toBe(true);
    expect(isPathWithin(root, 'D:\\app\\dist-evil\\index.html')).toBe(false);
    expect(isPathWithin(root, 'D:\\app\\dist\\..\\package.json')).toBe(false);
    expect(isPathWithin('/srv/app/dist', '/srv/app/dist/assets/app.js')).toBe(true);
    expect(isPathWithin('/srv/app/dist', '/srv/app/dist2/app.js')).toBe(false);
    expect(isPathWithin('/srv/app/dist', '/etc/passwd')).toBe(false);
  });
});

describe('navigation and renderer request policy', () => {
  it('only allows the local SPA entry document (hash routes do not navigate)', () => {
    expect(isAllowedAppNavigation(APP_ENTRY_URL)).toBe(true);
    expect(isAllowedAppNavigation(`${APP_ENTRY_URL}#/tasks/task-1`)).toBe(true);
    expect(isAllowedAppNavigation('https://example.com/')).toBe(false);
    expect(isAllowedAppNavigation('http://127.0.0.1:18787/api/v1/health')).toBe(false);
    expect(isAllowedAppNavigation('app://applyagent/other.html')).toBe(false);
    expect(isAllowedAppNavigation('app://evil/index.html')).toBe(false);
    expect(isAllowedAppNavigation('app://applyagent/index.html.evil')).toBe(false);
    expect(isAllowedAppNavigation('file:///C:/Windows/win.ini')).toBe(false);
    expect(isAllowedAppNavigation('javascript:alert(1)')).toBe(false);
  });

  it('blocks every network, file and unknown scheme from the renderer session', () => {
    expect(isAllowedRendererRequest(`${APP_ORIGIN}/index.html`)).toBe(true);
    expect(isAllowedRendererRequest('data:text/plain,ok')).toBe(true);
    expect(isAllowedRendererRequest('blob:app://applyagent/123')).toBe(true);
    for (const blocked of [
      'http://127.0.0.1:18787/api/v1/health',
      'https://example.com/',
      'ws://127.0.0.1:18787/ws',
      'wss://example.com/ws',
      'file:///C:/Windows/win.ini',
      'ftp://127.0.0.1/file',
      'gopher://127.0.0.1/',
      'not a url',
    ]) {
      expect(isAllowedRendererRequest(blocked), blocked).toBe(false);
    }
  });
});

describe('hardened webPreferences and CSP', () => {
  it('keeps sandbox, context isolation and Node isolation enabled by default', () => {
    const prefs = buildHardenedWebPreferences('C:\\app\\preload.js', false);
    expect(prefs).toEqual({
      preload: 'C:\\app\\preload.js',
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
      devTools: false,
      experimentalFeatures: false,
      plugins: false,
      enableWebSQL: false,
    });
  });

  it('disables devTools unless explicitly enabled in an unpackaged dev build', () => {
    expect(isDevToolsAllowed(false, undefined)).toBe(false);
    expect(isDevToolsAllowed(false, '0')).toBe(false);
    expect(isDevToolsAllowed(true, '1')).toBe(false);
    expect(isDevToolsAllowed(false, '1')).toBe(true);
  });

  it('ships a strict CSP with no remote connect sources', () => {
    expect(RENDERER_CSP).toContain("default-src 'self'");
    expect(RENDERER_CSP).toContain("script-src 'self'");
    expect(RENDERER_CSP).toContain("connect-src 'none'");
    expect(RENDERER_CSP).toContain("object-src 'none'");
    expect(RENDERER_CSP).toContain("frame-src 'none'");
    expect(RENDERER_CSP).toContain("frame-ancestors 'none'");
    expect(SECURITY_HEADERS['Content-Security-Policy']).toBe(RENDERER_CSP);
    expect(SECURITY_HEADERS['X-Content-Type-Options']).toBe('nosniff');
    expect(SECURITY_HEADERS['X-Frame-Options']).toBe('DENY');
  });
});
