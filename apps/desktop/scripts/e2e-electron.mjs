/**
 * Electron end-to-end verification (Gate B + Gate C + Gate D, Windows dev environment).
 *
 * Launches the real desktop app in local-mock mode (real Python backend + local Mock ATS),
 * drives the complete GUI flow required by Sprint 04: upload PDF resume -> confirm profile
 * fields -> edit profile (including 409 stale revision) -> create task -> watch Agent ->
 * answer human request with remembered scope -> review sanitized manifest -> approve ->
 * verify success -> query application record -> manage memories (FTS search / edit / delete /
 * conflict resolve) -> create second task and verify memory reuse without re-asking -> cancel ->
 * duplicate guard -> duplicate-click idempotency -> submit response loss fault injection
 * (verifying -> read-only verify succeeds, never auto-resubmits) -> Electron security hardening
 * assertions -> DOM/storage/artifact canary & token zero-leak audit -> screenshots -> shutdown
 * & child process cleanup.
 */

import { _electron as electron } from 'playwright';
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const appDir = path.resolve(__dirname, '..');
const repoRoot = path.resolve(appDir, '..', '..');
const pythonExe = path.join(repoRoot, '.venv', 'Scripts', 'python.exe');
const require = createRequire(import.meta.url);
const electronPath = require('electron');

const CANARY_ID = 'CANARY-ID-9988776655';
const CANARY_PHONE = '13900001234';
const VERIFY_FAULT_KEY = 'gate-d-verify-fault-1';
const IDEM_GUI_APP_KEY = 'gate-d-idem-gui-1';
const IDEM_BRIDGE_APP_KEY = 'gate-d-idem-bridge-1';

const artifactsDir = path.join(appDir, 'artifacts', 'screenshots');
fs.mkdirSync(artifactsDir, { recursive: true });
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'applyagent-e2e-'));
const runtimeInfoFile = path.join(tmpDir, 'runtime-info.json');
const openExternalLogPath = path.join(tmpDir, 'open-external.log');
const appDataDir = path.join(tmpDir, 'app-data');
const pdfPath = path.join(tmpDir, 'gate-c-resume.pdf');

const report = {
  startedAt: new Date().toISOString(),
  steps: [],
  screenshots: [],
  security: {},
  cleanup: {},
  pass: false,
};

function logStep(name, detail = '') {
  report.steps.push({ name, detail });
  console.log(`[e2e] ${name}${detail ? ` — ${detail}` : ''}`);
}

function assert(condition, message) {
  if (!condition) throw new Error(`ASSERTION FAILED: ${message}`);
}

async function waitUntil(predicate, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`Timed out waiting for ${label}`);
}

function isProcessAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return err && err.code === 'EPERM';
  }
}

function isPortOpen(port) {
  return new Promise((resolve) => {
    const socket = net.connect({ host: '127.0.0.1', port });
    const done = (open) => {
      socket.destroy();
      resolve(open);
    };
    socket.setTimeout(500);
    socket.once('connect', () => done(true));
    socket.once('timeout', () => done(false));
    socket.once('error', () => done(false));
  });
}

async function capture(window, name) {
  const filePath = path.join(artifactsDir, name);
  await window.screenshot({ path: filePath });
  report.screenshots.push(path.basename(filePath));
  console.log(`[e2e] screenshot saved: ${filePath}`);
}

async function assertNoCanary(window, label) {
  const probe = await window.evaluate(() => {
    const storage = {};
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      storage[`local:${key}`] = localStorage.getItem(key) ?? '';
    }
    for (let i = 0; i < sessionStorage.length; i += 1) {
      const key = sessionStorage.key(i);
      storage[`session:${key}`] = sessionStorage.getItem(key) ?? '';
    }
    return {
      text: document.body.innerText,
      html: document.documentElement.outerHTML,
      storage: JSON.stringify(storage),
      cookies: document.cookie,
    };
  });
  for (const blob of [probe.text, probe.html, probe.storage, probe.cookies]) {
    assert(!blob.includes(CANARY_ID), `canary ID leaked in DOM/storage at ${label}`);
    assert(!blob.includes(CANARY_PHONE), `canary phone leaked in DOM/storage at ${label}`);
    assert(!blob.includes('Bearer '), `authorization header leaked in DOM/storage at ${label}`);
  }
}

function httpGetText(url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => {
        body += chunk;
      });
      res.on('end', () => resolve({ status: res.statusCode ?? 0, body }));
    });
    req.on('error', reject);
    req.setTimeout(5000, () => req.destroy(new Error('mock ATS request timeout')));
  });
}

function countApplicationKey(html, key) {
  return html.split(`data-application-key="${key}"`).length - 1;
}

function httpPost(url) {
  return new Promise((resolve, reject) => {
    const parsed = new URL(url);
    const req = http.request(
      {
        hostname: parsed.hostname,
        port: parsed.port,
        path: `${parsed.pathname}${parsed.search}`,
        method: 'POST',
      },
      (res) => {
        let body = '';
        res.setEncoding('utf8');
        res.on('data', (chunk) => {
          body += chunk;
        });
        res.on('end', () => resolve({ status: res.statusCode ?? 0, body }));
      },
    );
    req.on('error', reject);
    req.setTimeout(5000, () => req.destroy(new Error('mock ATS POST timeout')));
    req.end();
  });
}

function scanDirectoryForStrings(rootDir, needles) {
  const hits = [];
  const stack = [rootDir];
  while (stack.length > 0) {
    const current = stack.pop();
    let entries = [];
    try {
      entries = fs.readdirSync(current, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) {
        stack.push(full);
      } else if (entry.isFile()) {
        let text;
        try {
          text = fs.readFileSync(full, 'utf-8');
        } catch {
          // Transient SQLite WAL/SHM files may disappear while the audit scans app-data.
          continue;
        }
        for (const needle of needles) {
          if (text.includes(needle)) hits.push(`${path.relative(repoRoot, full)} :: ${needle}`);
        }
      }
    }
  }
  return hits;
}

async function waitHeading(window, name, timeout = 15000) {
  await window.getByRole('heading', { name, level: 1 }).waitFor({ timeout });
}

const HUB_FOR_PAGE = {
  workbench: 'workbench',
  chat: 'workbench',
  discovery: 'discovery',
  'import-jobs': 'discovery',
  companies: 'discovery',
  tasks: 'tasks',
  lists: 'tasks',
  human: 'tasks',
  applications: 'tasks',
  resumes: 'resumes',
  profile: 'resumes',
  memories: 'resumes',
  settings: 'settings',
};

async function navTo(window, key, heading) {
  const hub = HUB_FOR_PAGE[key] || key;
  await window.locator(`[data-nav="${hub}"]`).click();
  if (key !== hub) {
    const tab = window.locator(`[data-hub-tab="${key}"]`);
    await tab.waitFor({ timeout: 10000 });
    await tab.click();
  }
  await waitHeading(window, heading);
}

async function pickResumeInDialog(window, dialog) {
  await dialog.locator('#resume_version_id').click();
  const option = window
    .locator('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option')
    .filter({ hasText: 'gate-c-resume.pdf' })
    .first();
  await option.waitFor({ timeout: 10000 });
  await option.click();
}

async function waitForProfileSaveDone(window) {
  await window.waitForFunction(
    () => {
      const btn = [...document.querySelectorAll('button')].find((b) =>
        (b.textContent || '').replace(/\s+/g, '').includes('保存全部修改'),
      );
      if (!btn) return false;
      return btn.disabled && !btn.classList.contains('ant-btn-loading');
    },
    null,
    { timeout: 15000 },
  );
}

async function pickMemoryName(window, modal, label) {
  const input = modal.locator('#memory-new-key');
  await input.click();
  await input.fill(label);
  await window.waitForFunction(
    (target) => {
      const dropdown = document.querySelector('.ant-select-dropdown:not(.ant-select-dropdown-hidden)');
      if (!dropdown) return false;
      const options = [...dropdown.querySelectorAll('.ant-select-item-option')];
      return options.length === 1 && options[0].textContent?.trim() === target;
    },
    label,
    { timeout: 10000 },
  );
  await window
    .locator('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option')
    .filter({ hasText: label })
    .first()
    .click();
  await modal
    .locator('.ant-select-selection-item')
    .filter({ hasText: label })
    .waitFor({ timeout: 10000 });
  await window
    .locator('.ant-select-dropdown:not(.ant-select-dropdown-hidden)')
    .waitFor({ state: 'hidden', timeout: 10000 })
    .catch(() => {});
}

async function fillMultistepDemo(window, dialog, applyUrl) {
  await dialog.getByRole('button', { name: '多步草稿表单' }).click();
  await dialog.locator('#apply_url').fill(applyUrl);
  await pickResumeInDialog(window, dialog);
}

// Generate the synthetic Chinese resume PDF used by the eval suites (pure fictional data).
const gen = spawnSync(
  pythonExe,
  [
    '-c',
    'import sys; from pathlib import Path; from eval.suites.sprint02 import make_synthetic_chinese_resume_pdf; Path(sys.argv[1]).write_bytes(make_synthetic_chinese_resume_pdf())',
    pdfPath,
  ],
  { cwd: repoRoot, encoding: 'utf8' },
);
if (gen.status !== 0) {
  console.error('[e2e] failed to generate synthetic resume PDF:', gen.stderr || gen.error);
  process.exit(1);
}

const env = { ...process.env };
for (const key of ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy']) {
  delete env[key];
}
env.APPLYAGENT_MOCK_ATS = '1';
env.APPLYAGENT_APP_DATA_DIR = appDataDir;
env.APPLYAGENT_USER_DATA_DIR = path.join(tmpDir, 'user-data');
env.APPLYAGENT_RUNTIME_INFO_FILE = runtimeInfoFile;
env.APPLYAGENT_OPEN_EXTERNAL_LOG = openExternalLogPath;
env.APPLYAGENT_PYTHON = pythonExe;
// Gate B: isolated persistent browser profile under temp app-data for takeover flow.
env.APPLYAGENT_BROWSER_PROFILE = 'e2e-takeover';
// Fault injection: Mock ATS persists this key's submission but drops the HTTP response.
env.APPLYAGENT_MOCK_ATS_DROP_RESPONSE_KEYS = VERIFY_FAULT_KEY;

let electronApp = null;
let exitCode = 0;

try {
  if (!fs.existsSync(electronPath)) {
    throw new Error(`Electron binary missing at ${electronPath}; run npm install first.`);
  }

  electronApp = await electron.launch({
    executablePath: electronPath,
    args: ['.'],
    cwd: appDir,
    env,
    timeout: 60000,
  });
  const mainProc = electronApp.process();
  const mainLogs = [];
  const captureMainLog = (chunk) => {
    mainLogs.push(String(chunk));
    // Keep enough main-process output so the early redacted-token startup line survives
    // the longer multi-task polling session for the leak audit below.
    if (mainLogs.length > 3000) mainLogs.shift();
  };
  mainProc?.stdout?.on('data', captureMainLog);
  mainProc?.stderr?.on('data', captureMainLog);

  const window = await electronApp.firstWindow({ timeout: 45000 });
  const consoleErrors = [];
  let securityProbeActive = false;
  window.on('console', (msg) => {
    if (msg.type() === 'error' && !securityProbeActive) consoleErrors.push(msg.text());
  });
  window.on('pageerror', (err) => {
    if (!securityProbeActive) consoleErrors.push(String(err));
  });

  await window.waitForFunction(
    () => {
      const el = document.querySelector('[data-testid="runtime-status"]');
      return Boolean(el && el.textContent && el.textContent.includes('自动执行服务运行中'));
    },
    null,
    { timeout: 45000 },
  );
  logStep('desktop boot', 'Electron window loaded, local backend healthy, worker running');

  const appEnv = await window.evaluate(() => window.applyAgent.getEnvironment());
  assert(appEnv.mode === 'local-mock' && appEnv.mockAtsBaseUrl, 'expected local-mock environment');
  const mockBase = appEnv.mockAtsBaseUrl;
  report.environment = { mode: appEnv.mode, appVersion: appEnv.appVersion };

  // --- Security assertions in renderer ---
  securityProbeActive = true;
  let security;
  try {
    security = await window.evaluate(async () => {
      const bridge = window.applyAgent;
      const bridgeKeys = bridge ? Object.keys(bridge).sort() : [];
      const forbiddenBridgeKeys = ['request', 'fetch', 'invoke', 'send', 'post', 'get', 'httpRequest'];
      let fetchBlocked = false;
      try {
        await fetch('http://127.0.0.1:9/');
      } catch {
        fetchBlocked = true;
      }
      const envBlob = JSON.stringify(await bridge.getEnvironment());
      return {
        href: window.location.href,
        hasBridge: typeof bridge === 'object' && bridge !== null,
        bridgeKeys,
        genericBridgeKeysPresent: forbiddenBridgeKeys.filter((k) => bridgeKeys.includes(k)),
        envHasSecretMaterials: /token|bearer|authorization/i.test(envBlob),
        typeofRequire: typeof window.require,
        typeofProcess: typeof window.process,
        csp: document
          .querySelector('meta[http-equiv="Content-Security-Policy"]')
          ?.getAttribute('content'),
        fetchBlockedByCsp: fetchBlocked,
        bearerInDom: document.documentElement.innerHTML.includes('Bearer '),
      };
    });
  } finally {
    securityProbeActive = false;
  }
  report.security = security;
  assert(security.href.startsWith('app://applyagent/'), `unexpected renderer origin ${security.href}`);
  assert(security.hasBridge, 'window.applyAgent bridge missing');
  assert(security.genericBridgeKeysPresent.length === 0, 'generic proxy method exposed on bridge');
  assert(!security.envHasSecretMaterials, 'environment payload must not contain token material');
  assert(security.typeofRequire === 'undefined', 'Node require leaked into renderer');
  assert(security.typeofProcess === 'undefined', 'Node process leaked into renderer');
  assert(security.fetchBlockedByCsp, 'renderer network fetch must be blocked by CSP connect-src none');
  assert(!security.bearerInDom, 'authorization header must not appear in renderer DOM');
  assert(
    security.bridgeKeys.length === 81 &&
      security.bridgeKeys.includes('importDiscoveryDoc') &&
      security.bridgeKeys.includes('importDiscoveryFile') &&
      security.bridgeKeys.includes('aiReparseResume') &&
      security.bridgeKeys.includes('onNotificationSelectTask') &&
      security.bridgeKeys.includes('listBackups') &&
      security.bridgeKeys.includes('createBackup') &&
      security.bridgeKeys.includes('exportBackup') &&
      security.bridgeKeys.includes('restoreBackup') &&
      security.bridgeKeys.includes('exportDiagnostics') &&
      security.bridgeKeys.includes('clearBrowserProfiles') &&
      security.bridgeKeys.includes('matchCareerJob') &&
      security.bridgeKeys.includes('optimizeResume') &&
      security.bridgeKeys.includes('listCareerJobRecommendations') &&
      security.bridgeKeys.includes('listDiscoverySources') &&
      security.bridgeKeys.includes('searchDiscoveryJobs') &&
      security.bridgeKeys.includes('listDiscoveredJobs') &&
      security.bridgeKeys.includes('openExternalLink') &&
      security.bridgeKeys.includes('sendVerificationCode') &&
      security.bridgeKeys.includes('listApplicationLists') &&
      security.bridgeKeys.includes('getApplicationList') &&
      security.bridgeKeys.includes('createApplicationList') &&
      security.bridgeKeys.includes('startApplicationList') &&
      security.bridgeKeys.includes('pauseApplicationList') &&
      security.bridgeKeys.includes('skipApplicationListItem') &&
      security.bridgeKeys.includes('retryApplicationListItem') &&
      security.bridgeKeys.includes('reorderApplicationListItems') &&
      security.bridgeKeys.includes('getLlmSettings') &&
      security.bridgeKeys.includes('updateLlmSettings') &&
      security.bridgeKeys.includes('testLlmConnection') &&
      security.bridgeKeys.includes('getAuthorizedSites') &&
      security.bridgeKeys.includes('revokeAuthorizedSite') &&
      security.bridgeKeys.includes('getTaskChat') &&
      security.bridgeKeys.includes('submitVerificationCode') &&
      security.bridgeKeys.includes('listChatConversations') &&
      security.bridgeKeys.includes('getChatConversation') &&
      security.bridgeKeys.includes('sendChatMessage') &&
      security.bridgeKeys.includes('deleteChatConversation') &&
      security.bridgeKeys.includes('upsertProfileField') &&
      security.bridgeKeys.includes('uploadProfilePhoto') &&
      security.bridgeKeys.includes('deleteProfileEntity') &&
      security.bridgeKeys.includes('listProfileAttachments') &&
      security.bridgeKeys.includes('uploadProfileAttachment') &&
      security.bridgeKeys.includes('deleteProfileAttachment') &&
      security.bridgeKeys.includes('startTaskEvents') &&
      security.bridgeKeys.includes('continueTakeover') &&
      security.bridgeKeys.includes('openTakeoverWindow') &&
      security.bridgeKeys.includes('clearTakeoverSession'),
    `business whitelist bridge methods missing: ${security.bridgeKeys.length}`,
  );
  logStep('security checks', `bridge methods=${security.bridgeKeys.length}, CSP fetch blocked, no Node globals`);

  // --- Security hardening assertions (S04-06): main-process prefs, protocol/CSP, renderer probes ---
  const mainSecurity = await electronApp.evaluate(({ app, BrowserWindow, webContents }) => {
    const wins = BrowserWindow.getAllWindows();
    const win = wins[0] ?? null;
    const prefs =
      win && typeof win.webContents.getLastWebPreferences === 'function'
        ? win.webContents.getLastWebPreferences()
        : null;
    return {
      isPackaged: app.isPackaged,
      windowCount: wins.length,
      webContentsCount: webContents.getAllWebContents().length,
      // getLastWebPreferences() exposes the effective hardening subset on Electron 40.
      contextIsolation: prefs?.contextIsolation,
      sandbox: prefs?.sandbox,
      nodeIntegration: prefs?.nodeIntegration,
      nodeIntegrationInSubFrames: prefs?.nodeIntegrationInSubFrames,
      webSecurity: prefs?.webSecurity,
      allowRunningInsecureContent: prefs?.allowRunningInsecureContent,
      webviewTag: prefs?.webviewTag,
      safeDialogs: prefs?.safeDialogs,
      experimentalFeatures: prefs?.experimentalFeatures,
    };
  });
  assert(mainSecurity.windowCount === 1, `expected one window at boot, got ${mainSecurity.windowCount}`);
  assert(mainSecurity.webContentsCount === 1, `expected one webContents, got ${mainSecurity.webContentsCount}`);
  assert(mainSecurity.contextIsolation === true, 'contextIsolation must be enabled');
  assert(mainSecurity.sandbox === true, 'sandbox must be enabled');
  assert(mainSecurity.nodeIntegration === false, 'nodeIntegration must be disabled');
  assert(mainSecurity.nodeIntegrationInSubFrames === false, 'nodeIntegrationInSubFrames must be disabled');
  assert(mainSecurity.webSecurity === true, 'webSecurity must stay enabled');
  assert(mainSecurity.allowRunningInsecureContent === false, 'insecure content must be disallowed');
  assert(mainSecurity.webviewTag === false, 'webviewTag must be disabled');
  assert(mainSecurity.safeDialogs === true, 'safeDialogs must be enabled');
  assert(mainSecurity.experimentalFeatures === false, 'experimentalFeatures must be disabled');

  const protocolSecurity = await electronApp.evaluate(async ({ net }) => {
    const probe = async (url) => {
      try {
        const res = await net.fetch(url);
        return {
          status: res.status,
          csp: res.headers.get('content-security-policy'),
          nosniff: res.headers.get('x-content-type-options'),
          frame: res.headers.get('x-frame-options'),
          referrer: res.headers.get('referrer-policy'),
          coop: res.headers.get('cross-origin-opener-policy'),
        };
      } catch (exc) {
        return { error: String(exc) };
      }
    };
    return {
      index: await probe('app://applyagent/index.html'),
      missing: await probe('app://applyagent/assets/does-not-exist.js'),
      traversalEncoded: await probe('app://applyagent/..%2f..%2fpackage.json'),
      traversalDots: await probe('app://applyagent/%2e%2e/%2e%2e/package.json'),
      traversalBackslash: await probe('app://applyagent/%2e%2e%5cpackage.json'),
      wrongHost: await probe('app://evil/index.html'),
    };
  });
  report.securityHardening = { mainProcess: mainSecurity, protocol: protocolSecurity };
  assert(protocolSecurity.index.status === 200, `app:// entry not served: ${JSON.stringify(protocolSecurity.index)}`);
  assert(
    typeof protocolSecurity.index.csp === 'string' &&
      protocolSecurity.index.csp.includes("script-src 'self'") &&
      protocolSecurity.index.csp.includes("connect-src 'none'") &&
      protocolSecurity.index.csp.includes("object-src 'none'") &&
      protocolSecurity.index.csp.includes("frame-ancestors 'none'"),
    `unexpected CSP header: ${protocolSecurity.index.csp}`,
  );
  assert(protocolSecurity.index.nosniff === 'nosniff', 'missing nosniff header');
  assert(protocolSecurity.index.frame === 'DENY', 'missing X-Frame-Options DENY');
  assert(protocolSecurity.index.referrer === 'no-referrer', 'missing Referrer-Policy');
  assert(protocolSecurity.index.coop === 'same-origin', 'missing Cross-Origin-Opener-Policy');
  assert(protocolSecurity.missing.status === 404, `missing asset should 404: ${JSON.stringify(protocolSecurity.missing)}`);
  for (const key of ['traversalEncoded', 'traversalDots', 'traversalBackslash', 'wrongHost']) {
    const status = protocolSecurity[key].status;
    // Chromium may normalize encoded dot segments before the handler; either way it never escapes the bundle root.
    assert(
      status === 403 || status === 404,
      `${key} must be rejected with 403/404, got ${JSON.stringify(protocolSecurity[key])}`,
    );
  }

  securityProbeActive = true;
  let rendererProbes;
  try {
    rendererProbes = await window.evaluate(async (mockBaseUrl) => {
      const violations = [];
      const onViolation = (event) => {
        violations.push(event.violatedDirective || event.effectiveDirective || 'unknown');
      };
      document.addEventListener('securitypolicyviolation', onViolation);

      let inlineScriptBlocked = false;
      try {
        const script = document.createElement('script');
        script.textContent = 'window.__agInlineExecuted = true;';
        document.head.appendChild(script);
        await new Promise((resolve) => setTimeout(resolve, 120));
        inlineScriptBlocked = window.__agInlineExecuted === undefined;
        script.remove();
        delete window.__agInlineExecuted;
      } catch {
        inlineScriptBlocked = true;
      }

      let fetchBlocked = false;
      try {
        await fetch(`${mockBaseUrl}/health`);
      } catch {
        fetchBlocked = true;
      }

      let popup = 'not-attempted';
      try {
        const w = window.open('https://example.com/', '_blank');
        popup = w === null ? 'null' : 'opened';
      } catch {
        popup = 'threw';
      }
      let popupApp = 'not-attempted';
      try {
        const w = window.open('app://applyagent/index.html', '_blank');
        popupApp = w === null ? 'null' : 'opened';
      } catch {
        popupApp = 'threw';
      }

      let requireBlocked = false;
      try {
        window.require('fs');
      } catch {
        requireBlocked = true;
      }
      const processAccessBlocked =
        typeof window.process === 'undefined' && typeof process === 'undefined';

      let notificationPermission = 'unsupported';
      try {
        notificationPermission = await Notification.requestPermission();
      } catch {
        notificationPermission = 'threw';
      }
      let geolocationPermission = 'unsupported';
      try {
        geolocationPermission = (await navigator.permissions.query({ name: 'geolocation' })).state;
      } catch {
        geolocationPermission = 'threw';
      }

      document.removeEventListener('securitypolicyviolation', onViolation);
      return {
        inlineScriptBlocked,
        cspViolations: [...new Set(violations)],
        fetchBlocked,
        popup,
        popupApp,
        requireBlocked,
        processAccessBlocked,
        globalAccess: {
          require: typeof window.require,
          process: typeof window.process,
          module: typeof window.module,
          Buffer: typeof window.Buffer,
          ipcRenderer: typeof window.ipcRenderer,
          electron: typeof window.electron,
          __dirname: typeof window.__dirname,
          bridgeFrozen: Object.isFrozen(window.applyAgent),
        },
        notificationPermission,
        geolocationPermission,
      };
    }, mockBase);
  } finally {
    securityProbeActive = false;
  }
  const postProbeSecurity = await electronApp.evaluate(({ BrowserWindow, webContents }) => ({
    windowCount: BrowserWindow.getAllWindows().length,
    webContentsCount: webContents.getAllWebContents().length,
  }));
  report.securityHardening = {
    mainProcess: mainSecurity,
    protocol: protocolSecurity,
    rendererProbes,
    postProbe: postProbeSecurity,
  };
  assert(rendererProbes.inlineScriptBlocked, 'CSP must block inline script execution');
  assert(rendererProbes.fetchBlocked, 'CSP connect-src none must block renderer fetch to local mock');
  assert(rendererProbes.popup === 'null', `window.open(remote) must be denied, got ${rendererProbes.popup}`);
  assert(rendererProbes.popupApp === 'null', `window.open(app://) must be denied, got ${rendererProbes.popupApp}`);
  assert(rendererProbes.requireBlocked, 'renderer require(fs) must be unavailable');
  assert(rendererProbes.processAccessBlocked, 'renderer process global must be unavailable');
  assert(rendererProbes.notificationPermission === 'denied', `notification permission must be denied, got ${rendererProbes.notificationPermission}`);
  assert(rendererProbes.geolocationPermission === 'denied', `geolocation permission must be denied, got ${rendererProbes.geolocationPermission}`);
  for (const [key, value] of Object.entries(rendererProbes.globalAccess)) {
    if (key === 'bridgeFrozen') continue;
    assert(value === 'undefined', `Node global ${key} leaked into renderer (typeof=${value})`);
  }
  assert(rendererProbes.globalAccess.bridgeFrozen === true, 'preload bridge object must be frozen');
  assert(
    postProbeSecurity.windowCount === 1 && postProbeSecurity.webContentsCount === 1,
    `renderer must not spawn extra windows: ${JSON.stringify(postProbeSecurity)}`,
  );
  logStep(
    'security hardening checks',
    'sandbox/contextIsolation on, strict CSP header, protocol traversal 403, popups/navigation blocked, permissions denied',
  );

  // --- 1) Resume upload + confirm all pending fields through the GUI ---
  await navTo(window, 'resumes', '我的简历');
  await window.locator('[data-testid="resume-file-input"]').setInputFiles(pdfPath);
  await window.getByText('简历识别结果').waitFor({ timeout: 25000 });
  const confirmAllBtn = window.getByRole('button', { name: /全部确认/ });
  await confirmAllBtn.waitFor({ timeout: 20000 });
  await assertNoCanary(window, 'resume upload page');
  await capture(window, 'gate-c-01-resume-pending.png');
  await confirmAllBtn.click();
  await window.getByText('该简历的识别信息已全部确认').waitFor({ timeout: 30000 });
  await assertNoCanary(window, 'resume confirmed page');
  logStep('resume uploaded and fields confirmed via GUI', 'synthetic PDF parsed; pending fields confirmed');

  // --- 2) Profile page: inline direct edit, masked values, stale-revision 409 ---
  await navTo(window, 'profile', '个人档案');
  const prefInput = window.locator('[data-field-key="preferred_city"] input');
  await prefInput.waitFor({ timeout: 15000 });
  const profileText = await window.locator('.ag-center-scroll').innerText();
  assert(profileText.includes('已加密保存'), 'private/secret profile fields must be hidden');
  await window
    .locator('[data-testid="profile-education-section"] [data-entry-key="edu_1"]')
    .waitFor({ timeout: 10000 });
  await window
    .locator('[data-testid="profile-education-section"] [data-entry-key="edu_2"]')
    .waitFor({ timeout: 10000 });
  const edu1School = await window
    .locator('[data-entry-key="edu_1"] [data-entry-field="university"] input')
    .inputValue();
  assert(edu1School.includes('星海理工大学'), `resume education not parsed into profile: ${edu1School}`);
  await assertNoCanary(window, 'profile page');

  const externalPatch = await window.evaluate(async () => {
    const fields = await window.applyAgent.listProfileFields();
    if (!fields.ok) return { ok: false };
    const field = fields.data.items.find((item) => item.field_key === 'preferred_city');
    if (!field) return { ok: false };
    const res = await window.applyAgent.patchProfileField(field.field_id, {
      value: '上海',
      expected_revision: field.version,
      sensitivity: 'public',
    });
    return res.ok ? { ok: true, version: res.data.version } : { ok: false };
  });
  assert(externalPatch.ok, `external profile update failed: ${JSON.stringify(externalPatch)}`);

  await prefInput.fill('杭州');
  await window.getByRole('button', { name: /保存全部修改/ }).click();
  await window.locator('.ant-alert-message', { hasText: '刚在别处被更新' }).waitFor({ timeout: 10000 });
  await window.waitForFunction(
    () => {
      const input = document.querySelector('[data-field-key="preferred_city"] input');
      return Boolean(input && input.value.includes('上海'));
    },
    null,
    { timeout: 10000 },
  );
  logStep('stale revision edit rejected with 409', 'concurrent value kept, UI showed VERSION_CONFLICT');

  await window.locator('[data-field-key="preferred_city"] input').fill('深圳');
  await window.getByRole('button', { name: /保存全部修改/ }).click();
  await window.waitForFunction(
    () => {
      const input = document.querySelector('[data-field-key="preferred_city"] input');
      return Boolean(input && input.value.includes('深圳'));
    },
    null,
    { timeout: 10000 },
  );
  await assertNoCanary(window, 'profile page after edit');
  await capture(window, 'gate-c-02-profile.png');
  logStep('profile edit succeeded', 'preferred_city updated inline with optimistic lock');

  // Family members: add, batch-save with encrypted private fields, edit and delete
  const familySection = window.locator('[data-testid="profile-family-section"]');
  await familySection.waitFor({ timeout: 10000 });
  await window.getByRole('button', { name: '添加家庭成员' }).click();
  await familySection.locator('[data-family-field="family_relation"] input').fill('父亲');
  await familySection.locator('[data-family-field="family_name"] input').fill('张建国');
  await familySection.locator('[data-family-field="family_employer"] input').fill('某机械厂');
  await familySection.locator('[data-family-field="family_phone"] input').fill('13800001234');
  await window.getByRole('button', { name: /保存全部修改/ }).click();
  await waitForProfileSaveDone(window);
  await familySection.locator('[data-family-key="family_1"]').waitFor({ timeout: 10000 });
  await window.waitForFunction(
    () => {
      const input = document.querySelector(
        '[data-family-key="family_1"] [data-family-field="family_relation"] input',
      );
      return Boolean(input && input.value === '父亲');
    },
    null,
    { timeout: 10000 },
  );
  const familyText = await familySection.innerText();
  assert(familyText.includes('已加密保存'), 'family private fields must be masked in UI');
  const familyStored = await window.evaluate(async () => {
    const res = await window.applyAgent.listProfileFields();
    if (!res.ok) return { ok: false };
    const items = res.data.items.filter((item) => item.entity_key === 'family_1');
    return {
      ok: true,
      count: items.length,
      phoneMasked: items.find((item) => item.field_key === 'family_phone')?.masked_value,
      nameMasked: items.find((item) => item.field_key === 'family_name')?.masked_value,
      hasPlainPhone: JSON.stringify(res.data).includes('13800001234'),
      hasPlainName: JSON.stringify(res.data).includes('张建国'),
    };
  });
  assert(
    familyStored.ok && familyStored.count === 4,
    `family fields not saved: ${JSON.stringify(familyStored)}`,
  );
  assert(familyStored.phoneMasked === '[SENSITIVE_MASKED]', 'family phone must be masked');
  assert(familyStored.nameMasked === '[SENSITIVE_MASKED]', 'family name must be masked');
  assert(!familyStored.hasPlainPhone && !familyStored.hasPlainName, 'family plaintext leaked');
  await assertNoCanary(window, 'profile family page');
  await familySection.scrollIntoViewIfNeeded();
  await capture(window, 'gate-c-02b-family.png');

  await familySection
    .locator('[data-family-key="family_1"] [data-family-field="family_employer"] input')
    .fill('某机械集团');
  await window.getByRole('button', { name: /保存全部修改/ }).click();
  await waitForProfileSaveDone(window);
  await window.waitForFunction(
    () => {
      const input = document.querySelector(
        '[data-family-key="family_1"] [data-family-field="family_employer"] input',
      );
      return Boolean(input && input.value === '某机械集团');
    },
    null,
    { timeout: 10000 },
  );

  await familySection
    .locator('[data-family-key="family_1"]')
    .getByRole('button', { name: /删\s*除/ })
    .click();
  await window.getByRole('button', { name: /保存全部修改/ }).click();
  await waitForProfileSaveDone(window);
  await window.waitForFunction(
    () => !document.querySelector('[data-family-key="family_1"]'),
    null,
    { timeout: 10000 },
  );
  const familyDeleted = await window.evaluate(async () => {
    const res = await window.applyAgent.listProfileFields();
    if (!res.ok) return { ok: false };
    const active = res.data.items.filter(
      (item) => item.entity_key === 'family_1' && item.current_revision_id !== null,
    );
    return {
      ok: true,
      activeCount: active.length,
      hasPlain: JSON.stringify(res.data).includes('13800001234'),
    };
  });
  assert(
    familyDeleted.ok && familyDeleted.activeCount === 0,
    `family member not deleted: ${JSON.stringify(familyDeleted)}`,
  );
  assert(!familyDeleted.hasPlain, 'deleted family plaintext leaked');
  logStep('family member CRUD worked', 'added, encrypted save, edited and deleted via batch save');

  // Other attachments: choose category, upload encrypted PDF, verify masked metadata, delete
  const attachmentSection = window.locator('[data-testid="profile-attachments-section"]');
  await attachmentSection.waitFor({ timeout: 10000 });
  await attachmentSection.scrollIntoViewIfNeeded();
  await attachmentSection.locator('.ant-select-selector').click();
  const categoryOption = window
    .locator('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option')
    .filter({ hasText: '成绩单' })
    .first();
  await categoryOption.waitFor({ timeout: 10000 });
  await categoryOption.click();
  await window.locator('[data-testid="profile-attachment-input"]').setInputFiles(pdfPath);
  await attachmentSection.getByText('gate-c-resume.pdf').first().waitFor({ timeout: 15000 });
  const attachmentInfo = await window.evaluate(async () => {
    const res = await window.applyAgent.listProfileAttachments();
    if (!res.ok) return { ok: false };
    const item = res.data.items.find((entry) => entry.display_name === 'gate-c-resume.pdf');
    return {
      ok: true,
      count: res.data.items.length,
      id: item?.attachment_id ?? null,
      mime: item?.mime ?? null,
      category: item?.category ?? null,
      size: item?.size_bytes ?? 0,
      hasVaultRef: JSON.stringify(res.data).includes('vault:attachment:'),
    };
  });
  assert(
    attachmentInfo.ok &&
      attachmentInfo.count >= 1 &&
      attachmentInfo.id &&
      attachmentInfo.mime === 'application/pdf' &&
      attachmentInfo.category === 'transcript',
    `profile attachment upload failed: ${JSON.stringify(attachmentInfo)}`,
  );
  assert(
    attachmentInfo.size > 0 && !attachmentInfo.hasVaultRef,
    'attachment metadata invalid or vault ref leaked',
  );
  const attachmentText = await attachmentSection.innerText();
  assert(
    attachmentText.includes('成绩单') && attachmentText.includes('已加密保存'),
    `attachment row missing friendly meta: ${attachmentText.slice(0, 160)}`,
  );
  await capture(window, 'gate-c-02c-attachments.png');
  await attachmentSection
    .locator(`[data-attachment-id="${attachmentInfo.id}"]`)
    .getByRole('button', { name: /删\s*除/ })
    .click();
  await window.getByRole('button', { name: '确认删除' }).click();
  await window.waitForFunction(
    (id) => !document.querySelector(`[data-attachment-id="${id}"]`),
    attachmentInfo.id,
    { timeout: 10000 },
  );
  const attachmentDeleted = await window.evaluate(async (id) => {
    const res = await window.applyAgent.listProfileAttachments();
    if (!res.ok) return { ok: false };
    return { ok: true, missing: !res.data.items.some((entry) => entry.attachment_id === id) };
  }, attachmentInfo.id);
  assert(
    attachmentDeleted.ok && attachmentDeleted.missing,
    `attachment still listed after delete: ${JSON.stringify(attachmentDeleted)}`,
  );
  logStep(
    'profile attachment CRUD worked',
    'uploaded encrypted PDF as transcript, listed metadata without vault ref, deleted via GUI',
  );

  // --- 3) First multistep task via GUI ---
  await navTo(window, 'tasks', '投递任务中心');
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const dialog = window.locator('.ant-modal-content');
  await dialog.waitFor({ timeout: 10000 });
  const firstTaskUrl = `${mockBase}/forms/multistep?step=1&draft_id=gate-c-flow-1&require_available_date=1`;
  await fillMultistepDemo(window, dialog, firstTaskUrl);
  await dialog.getByRole('button', { name: '创建任务' }).click();
  await window.waitForFunction(() => /^#\/tasks\/task-/.test(window.location.hash), null, {
    timeout: 20000,
  });
  const taskId = await window.evaluate(() => window.location.hash.split('/').pop());
  assert(taskId && taskId.startsWith('task-'), `invalid task id ${taskId}`);
  await waitHeading(window, '算法工程师（校招）');
  await window.waitForFunction(
    () => document.querySelectorAll('.ag-timeline-scroll .ag-event').length > 0,
    null,
    { timeout: 20000 },
  );
  await capture(window, '03-task-detail-queued.png');

  await window.getByRole('button', { name: '开始执行' }).click();
  await window.getByText('待人工', { exact: true }).first().waitFor({ timeout: 60000 });
  await window.waitForFunction(() => document.querySelectorAll('.ag-request-row').length > 0, null, {
    timeout: 20000,
  });
  const eventCount = await window.locator('.ag-timeline-scroll .ag-event').count();
  assert(eventCount >= 3, `expected >= 3 timeline events, got ${eventCount}`);
  await assertNoCanary(window, 'task waiting_human page');
  await capture(window, '04-task-detail-waiting-human.png');
  logStep('agent run observed in GUI', `state reached waiting_human, timeline events=${eventCount}`);

  // --- 4) Bridge envelope + validation checks from renderer ---
  const bridgeChecks = await window.evaluate(async (id) => {
    const task = await window.applyAgent.getTask(id);
    if (!task.ok) return { conflict: task, invalidId: null };
    const conflict = await window.applyAgent.startTask(id, {
      expected_revision: task.data.revision + 1000,
    });
    const invalidId = await window.applyAgent.getTask('../secrets');
    return { conflict, invalidId };
  }, taskId);
  report.bridgeChecks = {
    conflictOk: bridgeChecks.conflict?.ok,
    conflictCode: bridgeChecks.conflict?.error?.code ?? null,
    conflictStatus: bridgeChecks.conflict?.status ?? null,
    invalidIdCode: bridgeChecks.invalidId?.error?.code ?? null,
  };
  assert(bridgeChecks.conflict && bridgeChecks.conflict.ok === false, 'stale control call must fail');
  assert(
    ['VERSION_CONFLICT', 'STATE_CONFLICT'].includes(bridgeChecks.conflict.error.code),
    `unexpected conflict code ${bridgeChecks.conflict.error.code}`,
  );
  assert(
    bridgeChecks.invalidId && bridgeChecks.invalidId.error.code === 'INVALID_INPUT',
    `path-like id must be rejected by bridge validation, got ${JSON.stringify(bridgeChecks.invalidId)}`,
  );
  logStep('bridge envelope checks', `stale revision -> ${bridgeChecks.conflict.error.code}; traversal id rejected`);

  // --- 5) Human answer page: answer with remembered scope + auto-resume ---
  await navTo(window, 'human', '人工介入与投递审核');
  await window.getByText('补充缺失信息').waitFor({ timeout: 20000 });
  await window.waitForFunction(() => document.querySelectorAll('.ag-answer-card').length >= 1, null, {
    timeout: 20000,
  });
  const answerCard = window.locator('.ag-answer-card').first();
  const cardText = await answerCard.innerText();
  assert(
    cardText.includes('available_date') || cardText.includes('可到岗时间'),
    `unexpected pending request: ${cardText.slice(0, 120)}`,
  );
  await answerCard.locator('textarea').fill('2027-03-01');
  const answerText = await answerCard.innerText();
  assert(answerText.includes('自动记入 AI 记忆'), 'answer card should explain automatic memory');
  await assertNoCanary(window, 'human answer page');
  await capture(window, 'gate-c-03-human-answer.png');
  await answerCard.getByRole('button', { name: '提交回答并继续' }).click();
  await window.getByRole('heading', { name: '提交前确认清单' }).waitFor({ timeout: 60000 });
  await window.waitForFunction(
    () => {
      const text = document.body.innerText;
      return text.includes('需要填写的信息（') && text.includes('确认授权提交');
    },
    null,
    { timeout: 20000 },
  );
  await assertNoCanary(window, 'review page');
  await capture(window, 'gate-c-04-review.png');
  logStep('human answer auto-resumed to review', 'remember_scope=profile saved; sanitized review manifest shown');

  // --- 6) Approve review -> submission verified succeeded ---
  const reviewText = await window.locator('.ag-center-scroll').innerText();
  assert(reviewText.includes('提交前确认清单'), 'review panel missing');
  await window.getByText('我已核对以上申请信息').click();
  await window.getByRole('button', { name: '确认授权提交' }).click();
  await window.getByText('提交结果已核验成功', { exact: true }).waitFor({ timeout: 60000 });
  await assertNoCanary(window, 'submitted task page');
  await capture(window, 'gate-c-05-approved-result.png');
  logStep('review approved and submission verified', 'authorization accepted -> task succeeded');

  // Verify first task final state via bridge.
  const firstFinal = await window.evaluate(async (id) => {
    const task = await window.applyAgent.getTask(id);
    if (!task.ok) return null;
    return { state: task.data.state, revision: task.data.revision, latest_review_status: task.data.latest_review_status };
  }, taskId);
  report.firstTaskFinal = firstFinal;
  assert(firstFinal && firstFinal.state === 'succeeded', `first task not succeeded: ${JSON.stringify(firstFinal)}`);

  // --- 6b) Gate B: login takeover on local mock login-gated station ---
  await navTo(window, 'tasks', '投递任务中心');
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const takeoverDialog = window.locator('.ant-modal-content');
  await takeoverDialog.waitFor({ timeout: 10000 });
  await takeoverDialog.getByRole('button', { name: '标准表单' }).click();
  const takeoverUrl = `${mockBase}/forms/standard?app_key=gate-b-takeover&require_login=1`;
  await takeoverDialog.locator('#apply_url').fill(takeoverUrl);
  await takeoverDialog.getByPlaceholder('例如：后端开发工程师').fill('登录接管验证岗位');
  await pickResumeInDialog(window, takeoverDialog);
  await takeoverDialog.getByRole('button', { name: '创建任务' }).click();
  await window.waitForFunction(() => /^#\/tasks\/task-/.test(window.location.hash), null, {
    timeout: 20000,
  });
  const takeoverTaskId = await window.evaluate(() => window.location.hash.split('/').pop());
  assert(takeoverTaskId && takeoverTaskId.startsWith('task-'), `invalid takeover task id ${takeoverTaskId}`);
  await window.getByRole('button', { name: '开始执行' }).click();
  await window.getByText('待人工', { exact: true }).first().waitFor({ timeout: 60000 });

  await navTo(window, 'human', '人工介入与投递审核');
  const takeoverCard = window.locator('[data-takeover-kind="login"]').first();
  await takeoverCard.waitFor({ timeout: 25000 });
  const takeoverCardText = await takeoverCard.innerText();
  assert(
    takeoverCardText.includes('需要你本人完成网站登录') &&
      takeoverCardText.includes('不会读取、保存密码或验证码'),
    `takeover card copy missing: ${takeoverCardText.slice(0, 160)}`,
  );
  const initialReqId = await takeoverCard.getAttribute('data-request-id');
  assert(initialReqId && initialReqId.startsWith('req-'), `invalid takeover request id ${initialReqId}`);
  await assertNoCanary(window, 'login takeover banner');
  await capture(window, 'gate-b-01-login-takeover.png');

  // Open/focus browser window button via bridge-backed UI.
  await takeoverCard.getByRole('button', { name: '打开/聚焦浏览器窗口' }).click();
  await window.waitForTimeout(400);

  // "我已完成" BEFORE the user logged in -> backend re-observes and keeps waiting_human
  // with a brand-new pending login request (never advances blindly).
  await takeoverCard.getByRole('button', { name: '我已完成，请继续' }).click();
  let stillWaiting = null;
  try {
    await waitUntil(async () => {
      const res = await window.evaluate(async (id) => {
        const task = await window.applyAgent.getTask(id);
        const reqs = await window.applyAgent.listTaskRequests(id, 'all');
        const pending = reqs.ok ? reqs.data.items.filter((r) => r.status === 'pending') : [];
        return task.ok
          ? { state: task.data.state, pending }
          : { state: 'error', pending: [] };
      }, takeoverTaskId);
      stillWaiting = res;
      return (
        res.state === 'waiting_human' &&
        res.pending.length === 1 &&
        res.pending[0].kind === 'login' &&
        res.pending[0].request_id !== initialReqId
      );
    }, 25000, 'still waiting_human with new login request');
  } catch (exc) {
    report.takeover = { takeoverTaskId, initialReqId, stillWaiting };
    throw exc;
  }
  assert(stillWaiting.state === 'waiting_human', 'premature continue must stay waiting_human');
  await window.getByRole('button', { name: '刷新' }).click();
  await window.waitForFunction(
    (oldId) => {
      const el = document.querySelector('[data-takeover-kind="login"]');
      return Boolean(el && el.getAttribute('data-request-id') && el.getAttribute('data-request-id') !== oldId);
    },
    initialReqId,
    { timeout: 20000 },
  );

  // Simulate the user completing QR login in the visible browser page, then click continue.
  const grant = await httpPost(`${mockBase}/api/mock/session/grant?kind=login`);
  assert(grant.status === 200, `mock grant failed: ${grant.status}`);
  await window.waitForTimeout(900);
  const refreshedCard = window.locator('[data-takeover-kind="login"]').first();
  await refreshedCard.getByRole('button', { name: '我已完成，请继续' }).click();
  let takeoverFinal = null;
  await waitUntil(async () => {
    takeoverFinal = await window.evaluate(async (id) => {
      const task = await window.applyAgent.getTask(id);
      return task.ok ? { state: task.data.state, revision: task.data.revision } : null;
    }, takeoverTaskId);
    return Boolean(takeoverFinal && takeoverFinal.state === 'review');
  }, 45000, 'takeover task to reach review after login');
  assert(takeoverFinal.state === 'review', `takeover task did not reach review: ${JSON.stringify(takeoverFinal)}`);
  await assertNoCanary(window, 'login takeover resumed');
  await capture(window, 'gate-b-02-login-resumed.png');
  // Cancel the review task (no submission) so its browser session closes cleanly.
  await window.evaluate(async (id) => {
    const task = await window.applyAgent.getTask(id);
    if (task.ok) await window.applyAgent.cancelTask(id, { expected_revision: task.data.revision });
  }, takeoverTaskId);
  await waitUntil(async () => {
    const res = await window.evaluate(async (id) => {
      const task = await window.applyAgent.getTask(id);
      return task.ok ? task.data.state : 'error';
    }, takeoverTaskId);
    return res === 'cancelled';
  }, 15000, 'takeover review task cancelled');
  report.takeover = {
    takeoverTaskId,
    initialReqId,
    afterPrematureContinue: stillWaiting,
    finalState: takeoverFinal,
  };
  logStep(
    'login takeover closed loop',
    'premature continue stayed waiting_human -> mocked user login -> resumed to review (no submit)',
  );

  // --- 7) Applications page ---
  await navTo(window, 'applications', '投递记录');
  await window.locator('.ant-tag', { hasText: '已核验成功' }).first().waitFor({ timeout: 20000 });
  await window.getByText('算法工程师（校招）').first().waitFor({ timeout: 10000 });
  await assertNoCanary(window, 'applications page');
  await capture(window, 'gate-c-06-applications.png');
  logStep('application record visible', 'verified_success record with receipt shown');

  // --- 8) Memories page: saved answer, FTS search, CRUD, conflict resolution ---
  await navTo(window, 'memories', 'AI 记忆');
  await window.getByText('可到岗时间').first().waitFor({ timeout: 15000 });
  const memText = await window.locator('.ag-center-scroll').innerText();
  assert(memText.includes('2027-03-01'), 'remembered human answer not visible in memories');
  assert(!memText.includes('available_date'), 'raw memory key leaked to memories page');
  await assertNoCanary(window, 'memories page');
  await capture(window, 'gate-c-07-memories.png');

  const searchInput = window.locator('.ag-center-scroll input[placeholder*="搜索已保存的内容"]');
  await searchInput.fill('2027-03-01');
  await searchInput.press('Enter');
  await window.getByText(/搜索「2027-03-01」命中/).first().waitFor({ timeout: 10000 });
  await window.locator('.ant-table-row').filter({ hasText: '可到岗时间' }).waitFor({ timeout: 10000 });
  await searchInput.fill('');
  await window.waitForFunction(() => document.body.innerText.includes('第 1 页'), null, {
    timeout: 10000,
  });
  logStep('FTS5 memory search worked', '可到岗时间 memory found by value');

  // Create memory
  await window.getByRole('button', { name: '手动添加' }).click();
  const newMemModal = window.locator('.ant-modal-content');
  await newMemModal.waitFor({ timeout: 10000 });
  await pickMemoryName(window, newMemModal, '兴趣爱好');
  await newMemModal.locator('#memory-new-value').fill('熟悉分布式系统与高并发后端');
  await newMemModal.getByRole('button', { name: '保存记忆' }).click();
  await newMemModal.waitFor({ state: 'detached', timeout: 10000 });
  const hobbyRow = window.locator('.ant-table-row').filter({ hasText: '兴趣爱好' });
  await hobbyRow.waitFor({ timeout: 10000 });

  // Search (FTS) then clear
  await searchInput.fill('分布式');
  await searchInput.press('Enter');
  await window.getByText(/搜索「分布式」命中/).first().waitFor({ timeout: 10000 });
  await window.locator('.ant-table-row').filter({ hasText: '兴趣爱好' }).waitFor({ timeout: 10000 });
  await searchInput.fill('');
  await window.waitForFunction(() => document.body.innerText.includes('第 1 页'), null, {
    timeout: 10000,
  });

  // Edit memory
  await window.locator('.ant-table-row').filter({ hasText: '兴趣爱好' }).getByRole('button', { name: /编\s*辑/ }).click();
  const editMemModal = window.locator('.ant-modal-content');
  await editMemModal.waitFor({ timeout: 10000 });
  await editMemModal.locator('#memory-edit-value').fill('熟悉分布式系统与云原生后端');
  await editMemModal.getByRole('button', { name: '保存修改' }).click();
  await editMemModal.waitFor({ state: 'detached', timeout: 10000 });
  await window
    .locator('.ant-table-row')
    .filter({ hasText: '兴趣爱好' })
    .filter({ hasText: '云原生后端' })
    .waitFor({ timeout: 10000 });

  // Delete memory
  await window.locator('.ant-table-row').filter({ hasText: '兴趣爱好' }).getByRole('button', { name: /删\s*除/ }).click();
  await window.getByRole('button', { name: '确认删除' }).click();
  await window.waitForFunction(() => !document.body.innerText.includes('兴趣爱好'), null, {
    timeout: 10000,
  });
  logStep('memory CRUD worked via GUI', 'created, FTS-searched, edited and deleted');

  // Conflict creation + keep-old resolution
  await window.getByRole('button', { name: '手动添加' }).click();
  const conflictModal1 = window.locator('.ant-modal-content');
  await conflictModal1.waitFor({ timeout: 10000 });
  await pickMemoryName(window, conflictModal1, '意向城市');
  await conflictModal1.locator('#memory-new-value').fill('上海');
  await conflictModal1.getByRole('button', { name: '保存记忆' }).click();
  await conflictModal1.waitFor({ state: 'detached', timeout: 10000 });
  await window.locator('.ant-table-row').filter({ hasText: '意向城市' }).first().waitFor({ timeout: 10000 });

  await window.getByRole('button', { name: '手动添加' }).click();
  const conflictModal2 = window.locator('.ant-modal-content');
  await conflictModal2.waitFor({ timeout: 10000 });
  await pickMemoryName(window, conflictModal2, '意向城市');
  await conflictModal2.locator('#memory-new-value').fill('北京');
  await conflictModal2.getByRole('button', { name: '保存记忆' }).click();
  await conflictModal2.waitFor({ state: 'detached', timeout: 10000 });
  const conflictRow = window.locator('.ant-table-row').filter({ hasText: '冲突待确认' }).first();
  await conflictRow.waitFor({ timeout: 10000 });
  await conflictRow.getByRole('button', { name: '保留旧值' }).click();
  await window.waitForFunction(
    () => {
      const rows = [...document.querySelectorAll('.ant-table-row')];
      return !rows.some((r) => r.textContent && r.textContent.includes('冲突待确认'));
    },
    null,
    { timeout: 10000 },
  );
  logStep('memory conflict resolved', 'same-key conflicting write prompted explicit keep-old choice');

  // --- 9) Second task: memory reuse without human re-ask ---
  await navTo(window, 'tasks', '投递任务中心');
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const dialog2 = window.locator('.ant-modal-content');
  await dialog2.waitFor({ timeout: 10000 });
  await fillMultistepDemo(
    window,
    dialog2,
    `${mockBase}/forms/multistep?step=1&draft_id=gate-c-flow-2&require_available_date=1`,
  );
  await dialog2.getByRole('button', { name: '创建任务' }).click();
  await window.waitForFunction(
    (prev) =>
      (/^#\/tasks\/task-/.test(window.location.hash) && window.location.hash !== `#/tasks/${prev}`) ||
      document.body.innerText.includes('检测到可能重复投递'),
    taskId,
    { timeout: 15000 },
  );
  if (
    await window
      .getByText('检测到可能重复投递')
      .first()
      .isVisible()
      .catch(() => false)
  ) {
    await window.getByRole('button', { name: '仍然创建新任务' }).click();
    await window.waitForFunction(
      (prev) => /^#\/tasks\/task-/.test(window.location.hash) && window.location.hash !== `#/tasks/${prev}`,
      taskId,
      { timeout: 15000 },
    );
  }
  const secondTaskId = await window.evaluate(() => window.location.hash.split('/').pop());
  assert(secondTaskId && secondTaskId !== taskId, 'second task id invalid');
  await waitHeading(window, '算法工程师（校招）');
  await window.getByRole('button', { name: '开始执行' }).click();
  await window.getByText('待审核', { exact: true }).first().waitFor({ timeout: 60000 });
  const reuseCheck = await window.evaluate(async (id) => {
    const task = await window.applyAgent.getTask(id);
    if (!task.ok) return { ok: false };
    const requests = await window.applyAgent.listTaskRequests(id, 'all');
    return {
      ok: true,
      state: task.data.state,
      pending: task.data.pending_request_count,
      requestCount: requests.ok ? requests.data.items.length : -1,
    };
  }, secondTaskId);
  report.memoryReuse = reuseCheck;
  assert(
    reuseCheck.ok &&
      reuseCheck.state === 'review' &&
      reuseCheck.pending === 0 &&
      reuseCheck.requestCount === 0,
    `memory was not reused in second task: ${JSON.stringify(reuseCheck)}`,
  );
  await capture(window, 'gate-c-08-memory-reuse.png');
  logStep('memory reused in follow-up task', 'second task reached review with 0 human requests');

  // --- 9b) Stale review snapshot handling (memory mutation invalidates pending snapshot) ---
  await navTo(window, 'human', '人工介入与投递审核');
  await window.getByRole('heading', { name: '提交前确认清单' }).waitFor({ timeout: 20000 });
  await window.getByRole('button', { name: '确认授权提交' }).waitFor({ timeout: 10000 });
  const probeCreated = await window.evaluate(async () => {
    const res = await window.applyAgent.createMemory({
      mem_key: 'gate_c_invalidation_probe',
      kind: 'preference',
      value: 'review invalidation probe',
      scope_type: 'profile',
      scope_id: 'global',
      sensitivity: 'public',
    });
    return res.ok;
  });
  assert(probeCreated, 'failed to create invalidation probe memory');
  await window.getByRole('button', { name: '刷新' }).click();
  await window.getByText('提交前确认已失效', { exact: true }).first().waitFor({ timeout: 15000 });
  const approveBtnCount = await window.getByRole('button', { name: '确认授权提交' }).count();
  assert(approveBtnCount === 0, 'approve button must disappear when review snapshot is invalid');
  await capture(window, 'gate-c-10-stale-review.png');
  logStep('stale review snapshot handled', 'memory mutation invalidated snapshot; approve hidden and warning shown');

  // Open second task detail from selected task bar and cancel it (review -> cancelled).
  await window.locator('.ag-selected-task-bar').getByRole('button').click();
  await window.waitForFunction((id) => window.location.hash === `#/tasks/${id}`, secondTaskId, {
    timeout: 10000,
  });
  await window.getByRole('button', { name: '取消任务' }).click();
  await window.getByRole('button', { name: '确认取消' }).click();
  await window.getByText('已取消', { exact: true }).first().waitFor({ timeout: 15000 });
  logStep('task control cancel worked', 'second task cancelled from review state');

  // --- 9c) Duplicate-click idempotency (GUI double click + same-key concurrent bridge calls) ---
  await navTo(window, 'tasks', '投递任务中心');
  const tasksBeforeIdem = await window.evaluate(async () => {
    const res = await window.applyAgent.listTasks({ limit: 100 });
    return res.ok ? res.data.items.map((t) => t.task_id) : [];
  });
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const idemDialog = window.locator('.ant-modal-content');
  await idemDialog.waitFor({ timeout: 10000 });
  await fillMultistepDemo(
    window,
    idemDialog,
    `${mockBase}/forms/multistep?step=1&draft_id=${IDEM_GUI_APP_KEY}`,
  );
  const createTaskBtn = idemDialog.getByRole('button', { name: '创建任务' });
  await createTaskBtn.evaluate((el) => {
    el.click();
    el.click();
  });
  await window.waitForFunction(
    (prevIds) => {
      if (!/^#\/tasks\/task-/.test(window.location.hash)) return false;
      const current = window.location.hash.split('/').pop();
      return !prevIds.includes(current);
    },
    tasksBeforeIdem,
    { timeout: 20000 },
  );
  const idemGuiTaskId = await window.evaluate(() => window.location.hash.split('/').pop());
  assert(idemGuiTaskId && !tasksBeforeIdem.includes(idemGuiTaskId), 'double-click task id invalid');
  await waitHeading(window, '算法工程师（校招）');

  const idemGuiCheck = await window.evaluate(async ({ before, appKey }) => {
    const res = await window.applyAgent.listTasks({ limit: 100 });
    if (!res.ok) return { ok: false };
    const ids = res.data.items.map((t) => t.task_id);
    const matches = res.data.items.filter((t) => t.application_key === appKey);
    return {
      ok: true,
      newCount: ids.filter((id) => !before.includes(id)).length,
      matchesCount: matches.length,
      taskId: matches.length === 1 ? matches[0].task_id : null,
    };
  }, { before: tasksBeforeIdem, appKey: IDEM_GUI_APP_KEY });
  assert(
    idemGuiCheck.ok && idemGuiCheck.newCount === 1 && idemGuiCheck.matchesCount === 1,
    `double-click created unexpected tasks: ${JSON.stringify(idemGuiCheck)}`,
  );

  const idemBridge = await window.evaluate(async ({ mockBaseUrl, appKey }) => {
    const key = 'gate-d-idem-bridge-key-001';
    const input = {
      apply_url: `${mockBaseUrl}/forms/multistep?step=1&draft_id=${appKey}`,
      company_name: '本地模拟企业',
      title: '算法工程师（校招）',
      form_type: 'multistep',
    };
    const [first, second] = await Promise.all([
      window.applyAgent.createTask(input, key),
      window.applyAgent.createTask(input, key),
    ]);
    const third = await window.applyAgent.createTask(input, key);
    const conflict = await window.applyAgent.createTask({ ...input, title: '不同岗位' }, key);
    const listed = await window.applyAgent.listTasks({ limit: 100 });
    const matches = listed.ok ? listed.data.items.filter((t) => t.application_key === appKey) : [];
    return {
      first: first.ok ? first.data.task_id : null,
      second: second.ok ? second.data.task_id : null,
      third: third.ok ? third.data.task_id : null,
      matchCount: matches.length,
      conflict: { ok: conflict.ok, status: conflict.status, code: conflict.error?.code ?? null },
    };
  }, { mockBaseUrl: mockBase, appKey: IDEM_BRIDGE_APP_KEY });
  report.idempotency = { guiDoubleClick: idemGuiCheck, bridgeSameKey: idemBridge };
  assert(
    idemBridge.first && idemBridge.first === idemBridge.second && idemBridge.first === idemBridge.third,
    `same idempotency key returned different tasks: ${JSON.stringify(idemBridge)}`,
  );
  assert(idemBridge.matchCount === 1, `same idempotency key created ${idemBridge.matchCount} tasks`);
  assert(
    idemBridge.conflict.ok === false &&
      idemBridge.conflict.status === 409 &&
      idemBridge.conflict.code === 'IDEMPOTENCY_CONFLICT',
    `different payload with the same key must conflict: ${JSON.stringify(idemBridge)}`,
  );
  logStep(
    'duplicate-click idempotency',
    'GUI double click -> 1 task; concurrent same-key bridge calls -> 1 task; conflicting payload -> 409 IDEMPOTENCY_CONFLICT',
  );

  // --- 10) Companies & jobs pages ---
  await navTo(window, 'companies', '企业岗位');
  await window.getByText('本地模拟企业').first().waitFor({ timeout: 15000 });
  await capture(window, 'gate-c-09-companies.png');
  await window.getByRole('tab', { name: '岗位列表' }).click();
  await window.getByText('算法工程师（校招）').first().waitFor({ timeout: 10000 });
  logStep('companies and jobs visible', 'imported company and job present in registry UI');

  // --- 10b) Model settings page ---
  await navTo(window, 'settings', '模型设置');
  await window.locator('#llm-local-url').waitFor({ timeout: 10000 });
  const localUrl = await window.locator('#llm-local-url').inputValue();
  assert(
    localUrl === 'http://127.0.0.1:11434/v1',
    `unexpected local base url: ${localUrl}`,
  );
  await window.getByText('未配置 Key').first().waitFor({ timeout: 10000 });
  await window.getByRole('button', { name: '保存设置' }).click();
  await window.getByText('模型设置已保存').waitFor({ timeout: 10000 });
  logStep('model settings page', 'local defaults loaded and saved through IPC whitelist');

  // --- 10c) AI assistant page (empty history + model-not-configured guidance) ---
  await navTo(window, 'chat', 'AI 助手');
  await window
    .getByRole('heading', { name: '你好，我是你的 AI 求职助手' })
    .waitFor({ timeout: 10000 });
  await window.getByText('AI 未启用').first().waitFor({ timeout: 10000 });
  logStep('ai assistant page', 'chat page loads, chat history IPC works, model guidance shown');

  // --- 10d) Career bridge calls + new Job Sheet Import page (飛书 / 本地表格导入) ---
  const careerBridge = await window.evaluate(async () => {
    const match = await window.applyAgent.matchCareerJob({
      jd_text: '负责后端开发，要求本科及以上学历，熟悉 Python、SQL，工作地点深圳。',
    });
    const opt = await window.applyAgent.optimizeResume({});
    const rec = await window.applyAgent.listCareerJobRecommendations({ limit: 5 });
    return {
      matchOk: match.ok,
      score: match.ok ? match.data.score : null,
      optOk: opt.ok,
      recCount: rec.ok ? rec.data.items.length : null,
    };
  });
  assert(
    careerBridge.matchOk === true &&
      careerBridge.optOk === true &&
      typeof careerBridge.recCount === 'number' &&
      careerBridge.recCount >= 1,
    `career planning bridge failed: ${JSON.stringify(careerBridge)}`,
  );
  await navTo(window, 'import-jobs', '飞书文档 / 本地表格导入');
  await window
    .getByRole('button', { name: '解析在线岗位文档' })
    .waitFor({ timeout: 10000 });
  logStep(
    'career bridge & job sheet import page',
    'career bridge works and JobSheetImportPage renders via discovery hub tab',
  );

  // --- 10e) Job discovery (找工作) page: multi-source search + 查看 opens official link ---
  await navTo(window, 'discovery', '找工作');
  await window.getByText('本地模拟招聘站（免登录）').first().waitFor({ timeout: 10000 });
  await window
    .getByPlaceholder('搜索岗位或公司名，例如：后端 / 产品 / 星海科技')
    .fill('后端');
  await window.getByRole('button', { name: '搜索岗位' }).click();
  const discCard = window.locator('.ag-disc-card').filter({ hasText: '后端开发工程师' }).first();
  await discCard.waitFor({ timeout: 20000 });
  const discCardText = await discCard.innerText();
  assert(discCardText.includes('星海科技'), `discovery card missing company: ${discCardText}`);
  assert(discCardText.includes('已收录'), `discovery card should be saved locally: ${discCardText}`);
  await discCard.getByRole('button', { name: /查看/ }).click();
  await waitUntil(() => {
    try {
      return fs
        .readFileSync(openExternalLogPath, 'utf-8')
        .includes(`${mockBase}/discovery/jobs/mock-backend`);
    } catch {
      return false;
    }
  }, 10000, 'openExternal log entry');
  const openedLinks = fs.readFileSync(openExternalLogPath, 'utf-8');
  assert(
    openedLinks.includes(`${mockBase}/discovery/jobs/mock-backend`),
    `unexpected external link: ${openedLinks}`,
  );
  await window.getByRole('tab', { name: /本地岗位库/ }).click();
  await window
    .getByRole('tabpanel')
    .locator('.ag-disc-card')
    .filter({ hasText: '后端开发工程师' })
    .first()
    .waitFor({ timeout: 10000 });
  logStep(
    'job discovery page',
    'channels load, mock source search returns card, 查看 opens official link, saved library updated',
  );

  // --- 11) Duplicate application guard through GUI ---
  await navTo(window, 'tasks', '投递任务中心');
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const duplicateDialog = window.locator('.ant-modal-content');
  await duplicateDialog.waitFor({ timeout: 10000 });
  await fillMultistepDemo(window, duplicateDialog, firstTaskUrl);
  await duplicateDialog.getByRole('button', { name: '创建任务' }).click();
  await window.getByText('检测到可能重复投递').waitFor({ timeout: 10000 });
  await duplicateDialog.getByRole('button', { name: '查看已有任务' }).click();
  await window.waitForFunction((id) => window.location.hash === `#/tasks/${id}`, taskId, {
    timeout: 10000,
  });
  logStep('duplicate guard', 'duplicate create warned and linked to existing task');

  // --- 11b) Submit response lost -> verifying -> read-only verify succeeds, never resubmits ---
  await navTo(window, 'tasks', '投递任务中心');
  await window.getByRole('button', { name: '新建投递任务' }).first().click();
  const faultDialog = window.locator('.ant-modal-content');
  await faultDialog.waitFor({ timeout: 10000 });
  await fillMultistepDemo(
    window,
    faultDialog,
    `${mockBase}/forms/multistep?step=1&draft_id=${VERIFY_FAULT_KEY}`,
  );
  await faultDialog.getByRole('button', { name: '创建任务' }).click();
  await window.waitForFunction(
    (prev) => /^#\/tasks\/task-/.test(window.location.hash) && window.location.hash !== `#/tasks/${prev}`,
    taskId,
    { timeout: 20000 },
  );
  const verifyTaskId = await window.evaluate(() => window.location.hash.split('/').pop());
  assert(verifyTaskId && verifyTaskId !== taskId, `verifying flow task id invalid: ${verifyTaskId}`);
  await waitHeading(window, '算法工程师（校招）');
  await window.getByRole('button', { name: '开始执行' }).click();
  await window.getByText('待审核', { exact: true }).first().waitFor({ timeout: 60000 });

  await navTo(window, 'human', '人工介入与投递审核');
  await window.getByRole('heading', { name: '提交前确认清单' }).waitFor({ timeout: 20000 });
  await window.getByText('我已核对以上申请信息').click();
  await window.getByRole('button', { name: '确认授权提交' }).click();
  await window.waitForFunction(
    () => (document.querySelector('.ag-center-scroll')?.innerText || '').includes('提交结果待核验'),
    null,
    { timeout: 60000 },
  );
  const verifyingState = await window.evaluate(async (id) => {
    const res = await window.applyAgent.getTask(id);
    return res.ok ? { state: res.data.state, revision: res.data.revision } : null;
  }, verifyTaskId);
  assert(
    verifyingState && verifyingState.state === 'verifying',
    `expected verifying state, got ${JSON.stringify(verifyingState)}`,
  );
  const humanTextWhileVerifying = await window.locator('.ag-center-scroll').innerText();
  assert(
    humanTextWhileVerifying.includes('防止重复投递') || humanTextWhileVerifying.includes('不会自动重提'),
    'verifying panel must explain no auto resubmit',
  );
  const approveButtonsWhileVerifying = await window.getByRole('button', { name: '确认授权提交' }).count();
  assert(approveButtonsWhileVerifying === 0, 'approve/resubmit button must not exist in verifying state');
  await assertNoCanary(window, 'verifying page');
  await capture(window, 'gate-d-01-verifying.png');

  const appsBeforeVerify = await httpGetText(`${mockBase}/applications`);
  const countBeforeVerify = countApplicationKey(appsBeforeVerify.body, VERIFY_FAULT_KEY);
  assert(
    countBeforeVerify === 1,
    `expected exactly 1 persisted submission before verify, got ${countBeforeVerify}`,
  );
  await new Promise((resolve) => setTimeout(resolve, 2500));
  const stateWhileWaiting = await window.evaluate(async (id) => {
    const task = await window.applyAgent.getTask(id);
    return task.ok ? task.data.state : null;
  }, verifyTaskId);
  const appsStillVerifying = await httpGetText(`${mockBase}/applications`);
  const countStillVerifying = countApplicationKey(appsStillVerifying.body, VERIFY_FAULT_KEY);
  assert(
    stateWhileWaiting === 'verifying' && countStillVerifying === 1,
    `verifying must never auto-resubmit (state=${stateWhileWaiting}, count=${countStillVerifying})`,
  );
  logStep(
    'submit response lost -> verifying',
    'state=verifying, approve button hidden, no auto resubmit, mock ATS persisted submission count=1',
  );

  await window.getByRole('button', { name: '打开原岗位网页核对' }).click();
  await window.getByText('提交结果已核验成功', { exact: true }).waitFor({ timeout: 60000 });
  const finalVerify = await window.evaluate(async (id) => {
    const task = await window.applyAgent.getTask(id);
    const apps = await window.applyAgent.listApplications({ limit: 100 });
    const record = apps.ok ? apps.data.items.find((a) => a.task_id === id) : null;
    return {
      task: task.ok ? { state: task.data.state, revision: task.data.revision } : null,
      application: record
        ? { result: record.result, receipt_id: record.receipt_id, application_key: record.application_key }
        : null,
    };
  }, verifyTaskId);
  await assertNoCanary(window, 'verify succeeded page');
  await capture(window, 'gate-d-02-verify-succeeded.png');
  const appsAfterVerify = await httpGetText(`${mockBase}/applications`);
  const countAfterVerify = countApplicationKey(appsAfterVerify.body, VERIFY_FAULT_KEY);
  report.verifyingFlow = {
    taskId: verifyTaskId,
    verifyingState: verifyingState.state,
    submissionCountBeforeVerify: countBeforeVerify,
    submissionCountWhileVerifying: countStillVerifying,
    submissionCountAfterVerify: countAfterVerify,
    finalTask: finalVerify.task,
    application: finalVerify.application,
  };
  assert(
    finalVerify.task && finalVerify.task.state === 'succeeded',
    `verify flow task not succeeded: ${JSON.stringify(finalVerify)}`,
  );
  assert(
    finalVerify.application && finalVerify.application.result === 'verified_success',
    `missing verified application record: ${JSON.stringify(finalVerify)}`,
  );
  assert(
    countAfterVerify === 1,
    `read-only verify must not create another submission (count=${countAfterVerify})`,
  );
  logStep(
    'read-only verify succeeded without resubmission',
    'state=succeeded, application=verified_success, mock ATS persisted submission count still 1',
  );

  // --- 12) Final list + workbench screenshots, layout & console checks ---
  await navTo(window, 'tasks', '投递任务中心');
  await window.waitForFunction(() => document.querySelectorAll('.ant-table-row').length >= 1, null, {
    timeout: 15000,
  });
  await assertNoCanary(window, 'final tasks list');
  await capture(window, '02-tasks.png');
  await capture(window, 'gate-d-03-tasks-idempotency.png');

  await navTo(window, 'workbench', '求职工作台');
  await window.waitForFunction(() => document.querySelectorAll('.ag-list-row').length >= 1, null, {
    timeout: 15000,
  });
  const workbenchText = await window.locator('.ag-center-scroll').innerText();
  assert(workbenchText.includes('待处理事项'), 'workbench pending section missing');
  await assertNoCanary(window, 'final workbench');
  await capture(window, '01-workbench.png');
  logStep('screenshots captured', report.screenshots.join(', '));

  const layout = await window.evaluate(() => {
    const doc = document.documentElement;
    const center = document.querySelector('.ag-center-scroll');
    const right = document.querySelector('.ag-right');
    const sidebar = document.querySelector('.ag-sidebar');
    return {
      viewport: { w: window.innerWidth, h: window.innerHeight },
      bodyOverflowX: doc.scrollWidth > window.innerWidth + 1,
      centerOverflowX: center ? center.scrollWidth > center.clientWidth + 1 : null,
      sidebarWidth: sidebar ? Math.round(sidebar.getBoundingClientRect().width) : 0,
      rightWidth: right ? Math.round(right.getBoundingClientRect().width) : 0,
    };
  });
  report.layout = layout;
  assert(!layout.bodyOverflowX, 'page has horizontal overflow at default window size');
  assert(layout.centerOverflowX === false, 'center workspace overflows horizontally');
  assert(layout.sidebarWidth >= 200, `sidebar width too small: ${layout.sidebarWidth}`);
  assert(layout.rightWidth >= 320, `right collaboration panel width too small: ${layout.rightWidth}`);
  const rightDockText = await window.locator('.ag-right').innerText();
  assert(rightDockText.includes('AI 助手'), 'always-on right AI dock missing');

  const unexpectedConsoleErrors = consoleErrors.filter((text) => !text.includes('127.0.0.1:9'));
  report.rendererConsoleErrors = unexpectedConsoleErrors;
  assert(
    unexpectedConsoleErrors.length === 0,
    `renderer console errors: ${unexpectedConsoleErrors.join(' | ')}`,
  );

  // --- Top-frame navigation block probe (last: Chromium/Playwright may keep a prevented navigation pending) ---
  securityProbeActive = true;
  let navigationProbe;
  try {
    navigationProbe = await window.evaluate(async () => {
      const hrefBefore = window.location.href;
      try {
        window.location.href = 'https://example.com/';
      } catch {
        // blocked navigation
      }
      await new Promise((resolve) => setTimeout(resolve, 250));
      const remoteBlocked = window.location.href === hrefBefore;
      try {
        window.location.href = 'file:///C:/Windows/win.ini';
      } catch {
        // blocked navigation
      }
      await new Promise((resolve) => setTimeout(resolve, 250));
      const fileBlocked = window.location.href === hrefBefore;
      let anchorBlocked = false;
      try {
        const anchor = document.createElement('a');
        anchor.href = 'https://evil.example/';
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        await new Promise((resolve) => setTimeout(resolve, 250));
        anchorBlocked = window.location.href === hrefBefore;
      } catch {
        anchorBlocked = window.location.href === hrefBefore;
      }
      return {
        hrefBefore,
        hrefAfter: window.location.href,
        remoteBlocked,
        fileBlocked,
        anchorBlocked,
      };
    });
  } finally {
    securityProbeActive = false;
  }
  const postNavigationWindows = await electronApp.evaluate(({ BrowserWindow, webContents }) => ({
    windowCount: BrowserWindow.getAllWindows().length,
    webContentsCount: webContents.getAllWebContents().length,
  }));
  if (report.securityHardening) {
    report.securityHardening.navigationProbe = navigationProbe;
    report.securityHardening.postNavigation = postNavigationWindows;
  }
  assert(navigationProbe.remoteBlocked, 'remote navigation must be blocked');
  assert(navigationProbe.fileBlocked, 'file:// navigation must be blocked');
  assert(navigationProbe.anchorBlocked, 'anchor navigation to remote origin must be blocked');
  assert(
    postNavigationWindows.windowCount === 1 && postNavigationWindows.webContentsCount === 1,
    `navigation probes must not create windows: ${JSON.stringify(postNavigationWindows)}`,
  );
  logStep(
    'navigation/new-window boundary',
    'remote/file/anchor navigation stayed on app://applyagent/index.html; window count still 1',
  );

  // --- Gate B: clear isolated browser profile/session through whitelisted bridge ---
  const clearRes = await window.evaluate(() => window.applyAgent.clearTakeoverSession());
  report.takeoverProfileClear = clearRes;
  assert(clearRes && clearRes.ok === true, `clearTakeoverSession failed: ${JSON.stringify(clearRes)}`);
  assert(
    clearRes.data && clearRes.data.clear_queued === true && clearRes.data.profile === 'e2e-takeover',
    `unexpected clearTakeoverSession payload: ${JSON.stringify(clearRes)}`,
  );
  const profilePath = path.join(appDataDir, 'browser-profiles', 'e2e-takeover');
  await waitUntil(() => !fs.existsSync(profilePath), 10000, 'isolated browser profile cleared');
  logStep('browser profile session cleared', 'isolated e2e-takeover profile removed via bridge');

  // --- Artifact / DOM / token zero-leak audit ---
  const rendererLeaks = scanDirectoryForStrings(path.join(appDir, 'dist'), [
    CANARY_ID,
    CANARY_PHONE,
    'Bearer ',
    'Authorization',
  ]);
  const electronLeaks = scanDirectoryForStrings(path.join(appDir, 'dist-electron'), [
    CANARY_ID,
    CANARY_PHONE,
  ]);
  const appDataLeaks = scanDirectoryForStrings(appDataDir, [CANARY_ID, CANARY_PHONE]);
  const mainLogText = mainLogs.join('');
  const unredactedToken =
    mainLogText.match(/Session Token \(local use only\):\s*(?!\[REDACTED\])\S+/g) ?? [];
  const logCanaryLeaks = [CANARY_ID, CANARY_PHONE].filter((needle) => mainLogText.includes(needle));
  const tokenRedactedLogged = mainLogText.includes('Session Token (local use only): [REDACTED]');
  report.leakAudit = {
    rendererBundleLeaks: rendererLeaks,
    electronBundleLeaks: electronLeaks,
    appDataLeaks,
    mainLogCanaryLeaks: logCanaryLeaks,
    unredactedTokenInMainLogs: unredactedToken.length,
    tokenRedactedLogged,
    domCanaryChecks:
      'asserted across visited pages via assertNoCanary (body text + outerHTML + localStorage/sessionStorage + cookies)',
  };
  assert(rendererLeaks.length === 0, `renderer build leaked sensitive strings: ${rendererLeaks.join(', ')}`);
  assert(electronLeaks.length === 0, `electron build leaked canary strings: ${electronLeaks.join(', ')}`);
  assert(appDataLeaks.length === 0, `runtime app-data leaked canary strings: ${appDataLeaks.join(', ')}`);
  assert(logCanaryLeaks.length === 0, `main logs leaked canary values: ${logCanaryLeaks.join(', ')}`);
  assert(
    unredactedToken.length === 0,
    `unredacted session token leaked into main logs: ${unredactedToken[0]}`,
  );
  assert(tokenRedactedLogged, 'expected redacted session token line in main logs');
  logStep(
    'artifact & token leak audit',
    'renderer/electron builds and app-data contain no canary/token; main logs redact session token',
  );

  // --- Shutdown and child-process cleanup verification ---
  const runtimeInfo = JSON.parse(fs.readFileSync(runtimeInfoFile, 'utf-8'));
  report.runtimeInfo = runtimeInfo;
  assert(isProcessAlive(runtimeInfo.backend_pid), 'backend process should be alive before close');
  assert(isPortOpen(runtimeInfo.backend_port), 'backend port should be open before close');

  await electronApp.close();
  electronApp = null;

  await waitUntil(() => !isProcessAlive(runtimeInfo.backend_pid), 8000, 'backend process exit');
  if (runtimeInfo.mock_ats_pid) {
    await waitUntil(() => !isProcessAlive(runtimeInfo.mock_ats_pid), 8000, 'mock ATS process exit');
  }
  await waitUntil(async () => !(await isPortOpen(runtimeInfo.backend_port)), 5000, 'backend port release');
  report.cleanup = {
    backendPid: runtimeInfo.backend_pid,
    backendExited: !isProcessAlive(runtimeInfo.backend_pid),
    mockAtsPid: runtimeInfo.mock_ats_pid,
    mockAtsExited: runtimeInfo.mock_ats_pid ? !isProcessAlive(runtimeInfo.mock_ats_pid) : true,
    backendPortReleased: !(await isPortOpen(runtimeInfo.backend_port)),
  };
  logStep('shutdown cleanup', JSON.stringify(report.cleanup));

  report.pass = true;
  report.finishedAt = new Date().toISOString();
} catch (err) {
  exitCode = 1;
  report.error = err instanceof Error ? `${err.message}\n${err.stack ?? ''}` : String(err);
  console.error('[e2e] FAILED:', report.error);
  try {
    if (electronApp) await electronApp.close();
  } catch {
    // ignore close failure during error teardown
  }
} finally {
  const summaryPath = path.join(appDir, 'artifacts', 'gate-d-e2e-summary.json');
  fs.mkdirSync(path.dirname(summaryPath), { recursive: true });
  fs.writeFileSync(summaryPath, JSON.stringify(report, null, 2), 'utf-8');
  console.log(`[e2e] summary: ${summaryPath}`);
  try {
    const info = JSON.parse(fs.readFileSync(runtimeInfoFile, 'utf-8'));
    for (const pid of [info.backend_pid, info.mock_ats_pid]) {
      if (pid && isProcessAlive(pid)) {
        spawnSync('taskkill', ['/pid', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
      }
    }
  } catch {
    // runtime info may not exist
  }
  fs.rmSync(tmpDir, { recursive: true, force: true });
}

process.exit(exitCode);
