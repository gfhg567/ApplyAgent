/** Electron main process: owns the local backend, session token, and window security (ADR-009). */

import { app, BrowserWindow, Menu, dialog, ipcMain, protocol, session } from 'electron';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import type { AppEnvironment } from '../shared/protocol';
import { BackendClient } from './backendClient';
import { LocalRuntimeManager, type BackendRuntimeInfo } from './backend';
import { registerIpcHandlers, type IpcRegistration } from './ipc';

const APP_SCHEME = 'app';
const APP_HOST = 'applyagent';
const APP_ORIGIN = `${APP_SCHEME}://${APP_HOST}`;
const RENDERER_CSP =
  "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; " +
  "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'none'; " +
  "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

const MIME_TYPES: Record<string, string> = {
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

protocol.registerSchemesAsPrivileged([
  {
    scheme: APP_SCHEME,
    privileges: {
      standard: true,
      secure: true,
      supportFetchAPI: true,
      corsEnabled: true,
      bypassCSP: false,
    },
  },
]);

function registerAppProtocol(rendererDir: string): void {
  const root = path.resolve(rendererDir);
  const rootPrefix = root + path.sep;
  protocol.handle(APP_SCHEME, async (request) => {
    try {
      if (request.method !== 'GET') {
        return new Response('Method Not Allowed', { status: 405 });
      }
      const url = new URL(request.url);
      if (url.host !== APP_HOST) {
        return new Response('Forbidden', { status: 403 });
      }
      let rel = decodeURIComponent(url.pathname);
      if (rel === '/' || rel === '') rel = '/index.html';
      const normalized = path.normalize(rel).replace(/^([/\\])+/, '');
      const filePath = path.resolve(root, normalized);
      if (!filePath.startsWith(rootPrefix)) {
        return new Response('Forbidden', { status: 403 });
      }
      const data = await readFile(filePath);
      const ext = path.extname(filePath).toLowerCase();
      return new Response(new Uint8Array(data), {
        status: 200,
        headers: {
          'Content-Type': MIME_TYPES[ext] ?? 'application/octet-stream',
          'Content-Security-Policy': RENDERER_CSP,
          'X-Content-Type-Options': 'nosniff',
          'Cache-Control': 'no-cache',
        },
      });
    } catch {
      return new Response('Not Found', { status: 404 });
    }
  });
}

const localMock = process.argv.includes('--local-mock') || process.env.APPLYAGENT_MOCK_ATS === '1';

// The workbench is DOM/CSS only; software rendering is stable on headless/RDP Windows sessions.
app.disableHardwareAcceleration();

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  let runtimeManager: LocalRuntimeManager | null = null;
  let ipcRegistration: IpcRegistration | null = null;
  let mainWindow: BrowserWindow | null = null;
  let runtimeInfo: BackendRuntimeInfo | null = null;
  let quitting = false;

  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });

  const createWindow = (): BrowserWindow => {
    const win = new BrowserWindow({
      width: 1440,
      height: 900,
      minWidth: 1180,
      minHeight: 720,
      show: false,
      backgroundColor: '#ffffff',
      title: 'ApplyAgent',
      autoHideMenuBar: true,
      webPreferences: {
        preload: path.join(__dirname, 'preload.js'),
        contextIsolation: true,
        sandbox: true,
        nodeIntegration: false,
        nodeIntegrationInWorker: false,
        nodeIntegrationInSubFrames: false,
        webSecurity: true,
        allowRunningInsecureContent: false,
        spellcheck: false,
        webviewTag: false,
        safeDialogs: true,
        devTools: true,
      },
    });
    win.once('ready-to-show', () => win.show());
    win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    win.webContents.on('will-navigate', (event, url) => {
      if (!url.startsWith(`${APP_ORIGIN}/`)) {
        event.preventDefault();
      }
    });
    win.webContents.on('will-attach-webview', (event) => {
      event.preventDefault();
    });
    win.webContents.on('render-process-gone', (_event, details) => {
      console.error('[applyagent] renderer process gone:', details.reason);
    });
    return win;
  };

  app
    .whenReady()
    .then(async () => {
      Menu.setApplicationMenu(null);
      session.defaultSession.setPermissionRequestHandler((_wc, _permission, callback) => {
        callback(false);
      });
      session.defaultSession.setPermissionCheckHandler(() => false);

      const appDir = app.getAppPath();
      const repoRoot = path.resolve(appDir, '..', '..');
      const rendererDir = path.join(appDir, 'dist');
      const dataDir =
        process.env.APPLYAGENT_APP_DATA_DIR || path.join(app.getPath('userData'), 'app-data');

      registerAppProtocol(rendererDir);

      const env: AppEnvironment = {
        appVersion: app.getVersion(),
        mode: localMock ? 'local-mock' : 'production',
        mockAtsBaseUrl: null,
      };

      runtimeManager = new LocalRuntimeManager({ repoRoot, dataDir });
      try {
        runtimeInfo = await runtimeManager.start(env.mode);
      } catch (exc) {
        const message = exc instanceof Error ? exc.message : '本地服务启动失败';
        console.error('[applyagent] backend startup failed:', message);
        runtimeManager.killSync();
        dialog.showErrorBox('ApplyAgent 启动失败', message);
        app.exit(1);
        return;
      }
      env.mockAtsBaseUrl = runtimeInfo.mockAtsBaseUrl;

      const client = new BackendClient(runtimeInfo.baseUrl, runtimeInfo.token);
      ipcRegistration = registerIpcHandlers({
        ipcMain,
        client,
        env,
        maxUploadBytes: 5 * 1024 * 1024,
        getWindow: () => mainWindow,
      });

      mainWindow = createWindow();
      mainWindow.on('closed', () => {
        mainWindow = null;
      });
      await mainWindow.loadURL(`${APP_ORIGIN}/index.html`);
    })
    .catch((exc) => {
      console.error('[applyagent] fatal startup error:', exc);
      runtimeManager?.killSync();
      dialog.showErrorBox('ApplyAgent 启动失败', exc instanceof Error ? exc.message : String(exc));
      app.exit(1);
    });

  app.on('before-quit', (event) => {
    if (quitting) return;
    event.preventDefault();
    quitting = true;
    ipcRegistration?.dispose();
    ipcRegistration = null;
    const cleanup = runtimeManager ? runtimeManager.stop() : Promise.resolve();
    void cleanup.finally(() => {
      app.quit();
    });
  });

  app.on('window-all-closed', () => {
    app.quit();
  });

  process.on('exit', () => {
    runtimeManager?.killSync();
  });
}
