/** Electron main process: owns the local backend, session token, and window security (ADR-009). */

import {
  app,
  BrowserWindow,
  Menu,
  Notification,
  dialog,
  ipcMain,
  protocol,
  session,
  shell,
  type WebContents,
} from 'electron';
import { appendFile, readFile, realpath } from 'node:fs/promises';
import path from 'node:path';
import type { AppEnvironment } from '../shared/protocol';
import { BackendClient } from './backendClient';
import {
  LocalRuntimeManager,
  resolveBackendExecutable,
  type BackendRuntimeInfo,
} from './backend';
import { registerIpcHandlers, type IpcRegistration } from './ipc';
import {
  APP_ENTRY_URL,
  APP_SCHEME,
  SECURITY_HEADERS,
  buildHardenedWebPreferences,
  isAllowedAppNavigation,
  isAllowedRendererRequest,
  isDevToolsAllowed,
  isPathWithin,
  resolveAppAssetPath,
} from './security';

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

function registerAppProtocol(rendererDir: string, realRoot: string): void {
  protocol.handle(APP_SCHEME, async (request) => {
    try {
      const resolved = resolveAppAssetPath(rendererDir, request.url, request.method);
      if (resolved.status !== 200 || !resolved.filePath || !resolved.contentType) {
        const label =
          resolved.status === 405
            ? 'Method Not Allowed'
            : resolved.status === 404
              ? 'Not Found'
              : 'Forbidden';
        return new Response(label, {
          status: resolved.status,
          headers: { 'Content-Type': 'text/plain; charset=utf-8' },
        });
      }
      const realFile = await realpath(resolved.filePath);
      if (!isPathWithin(realRoot, realFile)) {
        return new Response('Forbidden', { status: 403 });
      }
      const data = await readFile(realFile);
      return new Response(new Uint8Array(data), {
        status: 200,
        headers: {
          'Content-Type': resolved.contentType,
          ...SECURITY_HEADERS,
        },
      });
    } catch {
      return new Response('Not Found', { status: 404 });
    }
  });
}

// Electron 40 reports app.isPackaged=true even for `electron .` (process.defaultApp=true),
// so detect packaged builds explicitly via process.defaultApp.
const isPackagedApp = !process.defaultApp;
const localMock = process.argv.includes('--local-mock') || process.env.APPLYAGENT_MOCK_ATS === '1';
// Packaged installs default to real-site mode (per-origin user consent + human review still required).
const realSitePilot =
  !localMock &&
  (process.argv.includes('--real-site-pilot') ||
    process.env.APPLYAGENT_REAL_SITE_PILOT === '1' ||
    isPackagedApp);
const visibleBrowser =
  realSitePilot || process.argv.includes('--visible-browser') || process.env.APPLYAGENT_HEADED === '1';
if (visibleBrowser) {
  process.env.APPLYAGENT_HEADED = '1';
}
if (realSitePilot) {
  process.env.APPLYAGENT_REAL_SITE_PILOT = '1';
  if (!process.env.APPLYAGENT_BROWSER_PROFILE) {
    process.env.APPLYAGENT_BROWSER_PROFILE = 'real-pilot';
  }
}

// The workbench is DOM/CSS only; software rendering is stable on headless/RDP Windows sessions.
app.disableHardwareAcceleration();

// Test runs can isolate Chromium user data so they never collide with a running desktop app.
const isolatedUserData = process.env.APPLYAGENT_USER_DATA_DIR;
if (isolatedUserData) {
  app.setPath('userData', isolatedUserData);
}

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

  // Apply navigation/new-window/webview hardening to every WebContents Electron ever creates.
  app.on('web-contents-created', (_event, contents: WebContents) => {
    contents.setWindowOpenHandler(() => ({ action: 'deny' }));
    contents.on('will-navigate', (event, url) => {
      if (!isAllowedAppNavigation(url)) event.preventDefault();
    });
    contents.on('will-redirect', (event, url) => {
      if (!isAllowedAppNavigation(url)) event.preventDefault();
    });
    contents.on('will-frame-navigate', (event) => {
      if (!isAllowedAppNavigation(event.url)) event.preventDefault();
    });
    contents.on('will-attach-webview', (event, webPreferences) => {
      event.preventDefault();
      delete webPreferences.preload;
      webPreferences.nodeIntegration = false;
      webPreferences.nodeIntegrationInSubFrames = false;
      webPreferences.contextIsolation = true;
      webPreferences.sandbox = true;
      webPreferences.webSecurity = true;
      webPreferences.allowRunningInsecureContent = false;
    });
    contents.on('render-process-gone', (_evt, details) => {
      console.error('[applyagent] renderer process gone:', details.reason);
    });
  });

  const createWindow = (): BrowserWindow => {
    const devTools = isDevToolsAllowed(isPackagedApp, process.env.APPLYAGENT_DEVTOOLS);
    const win = new BrowserWindow({
      width: 1440,
      height: 900,
      minWidth: 1180,
      minHeight: 720,
      show: false,
      backgroundColor: '#ffffff',
      title: 'ApplyAgent',
      autoHideMenuBar: true,
      webPreferences: buildHardenedWebPreferences(path.join(__dirname, 'preload.js'), devTools),
    });
    win.once('ready-to-show', () => win.show());
    return win;
  };

  app
    .whenReady()
    .then(async () => {
      Menu.setApplicationMenu(null);
      const ses = session.defaultSession;
      ses.setPermissionRequestHandler((_wc, _permission, callback) => {
        callback(false);
      });
      ses.setPermissionCheckHandler(() => false);
      ses.setDevicePermissionHandler(() => false);
      // Defense in depth on top of CSP `connect-src 'none'`: renderer can never issue remote/file requests.
      ses.webRequest.onBeforeRequest((details, callback) => {
        callback({ cancel: !isAllowedRendererRequest(details.url) });
      });

      if (process.platform === 'win32') {
        app.setAppUserModelId('com.applyagent.desktop');
      }
      const appDir = app.getAppPath();
      const repoRoot = isPackagedApp ? process.resourcesPath : path.resolve(appDir, '..', '..');
      const rendererDir = path.join(appDir, 'dist');
      const dataDir =
        process.env.APPLYAGENT_APP_DATA_DIR || path.join(app.getPath('userData'), 'app-data');
      const backendExecutable = isPackagedApp
        ? resolveBackendExecutable(process.resourcesPath)
        : null;
      if (isPackagedApp && !backendExecutable) {
        const message = `安装包缺少本地后端组件（${path.join(process.resourcesPath, 'backend')}），请重新安装 ApplyAgent。`;
        console.error('[applyagent]', message);
        runtimeManager?.killSync();
        dialog.showErrorBox('ApplyAgent 启动失败', message);
        app.exit(1);
        return;
      }

      let realRendererRoot = path.resolve(rendererDir);
      try {
        realRendererRoot = await realpath(rendererDir);
      } catch {
        // keep resolved path; protocol handler will return 404 until files exist
      }
      registerAppProtocol(rendererDir, realRendererRoot);

      const env: AppEnvironment = {
        appVersion: app.getVersion(),
        mode: localMock ? 'local-mock' : 'production',
        mockAtsBaseUrl: null,
        visibleBrowser,
        realSitePilot,
      };

      runtimeManager = new LocalRuntimeManager({
        repoRoot,
        dataDir,
        backendExecutable,
        resourcesPath: isPackagedApp ? process.resourcesPath : null,
      });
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
      const openExternalLog = process.env.APPLYAGENT_OPEN_EXTERNAL_LOG;
      ipcRegistration = registerIpcHandlers({
        ipcMain,
        client,
        env,
        maxUploadBytes: 5 * 1024 * 1024,
        getWindow: () => mainWindow,
        openExternal: async (url) => {
          // E2E/test hook: record validated links instead of launching the system browser.
          if (openExternalLog) {
            await appendFile(openExternalLog, `${url}\n`, 'utf-8');
            return;
          }
          await shell.openExternal(url);
        },
        appDataDir: dataDir,
        recentLogs: () => runtimeManager?.recentLogs ?? [],
        dialog: {
          saveFile: async (defaultFileName, filters) => {
            const options = { defaultPath: defaultFileName, filters: filters ?? [] };
            const owner = mainWindow && !mainWindow.isDestroyed() ? mainWindow : null;
            const res = owner
              ? await dialog.showSaveDialog(owner, options)
              : await dialog.showSaveDialog(options);
            if (res.canceled || !res.filePath) return null;
            return res.filePath;
          },
          openFile: async (filters) => {
            const options = { properties: ['openFile' as const], filters: filters ?? [] };
            const owner = mainWindow && !mainWindow.isDestroyed() ? mainWindow : null;
            const res = owner
              ? await dialog.showOpenDialog(owner, options)
              : await dialog.showOpenDialog(options);
            if (res.canceled || res.filePaths.length === 0) return null;
            return res.filePaths[0];
          },
        },
        relaunch: async () => {
          try {
            ipcRegistration?.dispose();
            ipcRegistration = null;
          } catch {
            // ignore dispose errors during restart
          }
          try {
            await runtimeManager?.stop();
          } catch {
            // ignore stop errors during restart
          }
          app.relaunch();
          app.exit(0);
        },
        onTakeoverRequired: (_taskId, kind) => {
          // Main-process desktop reminder for human login/captcha takeover (S05-02).
          try {
            if (Notification.isSupported()) {
              new Notification({
                title: kind === 'captcha' ? '需要你完成安全验证' : '需要你完成登录',
                body: '请在弹出的浏览器窗口中由你本人完成操作，然后回到 ApplyAgent 点击「我已完成，请继续」。',
                silent: true,
              }).show();
            }
          } catch {
            // notification is best-effort
          }
          try {
            shell.beep();
          } catch {
            // prompt tone is best-effort
          }
          if (mainWindow && !mainWindow.isDestroyed()) {
            mainWindow.flashFrame(true);
          }
        },
      });

      mainWindow = createWindow();
      mainWindow.on('closed', () => {
        mainWindow = null;
      });
      await mainWindow.loadURL(APP_ENTRY_URL);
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
