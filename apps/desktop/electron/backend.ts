/** Manages the local Python backend (and optional Mock ATS) child processes. */

import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { existsSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import path from 'node:path';
import readline from 'node:readline';

export interface BackendRuntimeInfo {
  baseUrl: string;
  token: string;
  port: number;
  pid: number;
  mockAtsBaseUrl: string | null;
  mode: 'production' | 'local-mock';
}

const TOKEN_RE = /Session Token \(local use only\):\s*(\S+)/;
const delay = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export async function findFreeLoopbackPort(): Promise<number> {
  return new Promise<number>((resolve, reject) => {
    const srv = createServer();
    srv.unref();
    srv.once('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address();
      if (addr && typeof addr === 'object') {
        const { port } = addr;
        srv.close(() => resolve(port));
      } else {
        srv.close(() => reject(new Error('无法分配本地回环端口')));
      }
    });
  });
}

export function resolvePythonExecutable(repoRoot: string): string {
  const override = process.env.APPLYAGENT_PYTHON;
  if (override && existsSync(override)) return override;
  const venv =
    process.platform === 'win32'
      ? path.join(repoRoot, '.venv', 'Scripts', 'python.exe')
      : path.join(repoRoot, '.venv', 'bin', 'python');
  if (existsSync(venv)) return venv;
  return process.platform === 'win32' ? 'python' : 'python3';
}

export function resolveBackendExecutable(resourcesPath: string): string | null {
  if (!resourcesPath) return null;
  const filename = process.platform === 'win32' ? 'applyagent-backend.exe' : 'applyagent-backend';
  const candidate = path.join(resourcesPath, 'backend', filename);
  return existsSync(candidate) ? candidate : null;
}

function buildChildEnv(resourcesPath?: string | null): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env };
  // The local runtime never needs an outbound proxy; loopback traffic must stay direct.
  delete env.HTTP_PROXY;
  delete env.HTTPS_PROXY;
  delete env.http_proxy;
  delete env.https_proxy;
  env.NO_PROXY = '127.0.0.1,localhost';
  env.PYTHONUNBUFFERED = '1';
  env.PYTHONIOENCODING = 'utf-8';
  if (resourcesPath) {
    const bundledBrowsers = path.join(resourcesPath, 'ms-playwright');
    if (existsSync(bundledBrowsers)) {
      env.PLAYWRIGHT_BROWSERS_PATH = bundledBrowsers;
    }
  }
  return env;
}

async function waitForHealth(
  url: string,
  headers: Record<string, string> | null,
  timeoutMs: number,
  abortReason: () => string | null,
): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const reason = abortReason();
    if (reason) throw new Error(reason);
    try {
      const res = await fetch(url, { headers: headers ?? undefined });
      if (res.ok) {
        await res.arrayBuffer();
        return;
      }
    } catch {
      // keep polling until deadline
    }
    await delay(150);
  }
  throw new Error(`等待本地服务就绪超时（${url}）`);
}

export function forceKillTree(child: ChildProcess | null): void {
  if (!child || child.pid === undefined) return;
  if (child.exitCode !== null || child.signalCode !== null) return;
  try {
    if (process.platform === 'win32') {
      spawnSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], {
        windowsHide: true,
        stdio: 'ignore',
      });
    } else {
      child.kill('SIGKILL');
    }
  } catch {
    try {
      child.kill();
    } catch {
      // process already gone
    }
  }
}

export async function terminateProcess(child: ChildProcess | null, timeoutMs = 5000): Promise<void> {
  if (!child || child.pid === undefined) return;
  if (child.exitCode !== null || child.signalCode !== null) return;
  await new Promise<void>((resolve) => {
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      resolve();
    };
    child.once('exit', finish);
    try {
      if (process.platform === 'win32') {
        spawnSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], {
          windowsHide: true,
          stdio: 'ignore',
        });
      } else {
        child.kill('SIGTERM');
      }
    } catch {
      forceKillTree(child);
    }
    const timer = setTimeout(() => {
      if (settled) return;
      forceKillTree(child);
      setTimeout(finish, 800);
    }, timeoutMs);
    timer.unref?.();
  });
}

export class LocalRuntimeManager {
  private readonly repoRoot: string;
  private readonly dataDir: string;
  private readonly python: string;
  private readonly backendExecutable: string | null;
  private readonly resourcesPath: string | null;
  private backendChild: ChildProcess | null = null;
  private mockChild: ChildProcess | null = null;
  private token = '';
  private port = 0;
  private mockPort: number | null = null;
  private stopping = false;
  private readonly logLines: string[] = [];

  constructor(opts: {
    repoRoot: string;
    dataDir: string;
    backendExecutable?: string | null;
    resourcesPath?: string | null;
  }) {
    this.repoRoot = opts.repoRoot;
    this.dataDir = opts.dataDir;
    this.backendExecutable = opts.backendExecutable ?? null;
    this.resourcesPath = opts.resourcesPath ?? null;
    this.python = this.backendExecutable ? '' : resolvePythonExecutable(opts.repoRoot);
  }

  get recentLogs(): string[] {
    return [...this.logLines];
  }

  private recordLog(prefix: string, line: string): void {
    let safe = line;
    if (this.token) safe = safe.replaceAll(this.token, '[REDACTED]');
    safe = safe.replace(/(Session Token \(local use only\):\s*)\S+/i, '$1[REDACTED]');
    const formatted = `${prefix} ${safe}`;
    this.logLines.push(formatted);
    if (this.logLines.length > 120) this.logLines.shift();
    console.log(formatted);
  }

  private pipeLines(child: ChildProcess, prefix: string, onLine?: (line: string) => void): void {
    for (const stream of [child.stdout, child.stderr]) {
      if (!stream) continue;
      const rl = readline.createInterface({ input: stream });
      rl.on('line', (line) => {
        onLine?.(line);
        this.recordLog(prefix, line);
      });
    }
  }

  async start(mode: 'production' | 'local-mock'): Promise<BackendRuntimeInfo> {
    this.stopping = false;
    try {
      return await this.startInternal(mode);
    } catch (exc) {
      await this.stop();
      throw exc;
    }
  }

  private async startInternal(mode: 'production' | 'local-mock'): Promise<BackendRuntimeInfo> {
    const localMock = mode === 'local-mock';

    if (localMock && !this.backendExecutable) {
      this.mockPort = await findFreeLoopbackPort();
      const mock = spawn(
        this.python,
        ['-m', 'eval.mock_ats', '--host', '127.0.0.1', '--port', String(this.mockPort)],
        {
          cwd: this.repoRoot,
          env: buildChildEnv(this.resourcesPath),
          windowsHide: true,
          stdio: ['ignore', 'pipe', 'pipe'],
        },
      );
      this.mockChild = mock;
      this.pipeLines(mock, '[mock-ats]');
      mock.on('exit', (code) => {
        if (!this.stopping) {
          this.recordLog('[mock-ats]', `exited unexpectedly (code=${code ?? 'null'})`);
        }
      });
      await waitForHealth(
        `http://127.0.0.1:${this.mockPort}/health`,
        null,
        20000,
        () => (mock.exitCode !== null ? `本地 Mock ATS 提前退出（code=${mock.exitCode}）` : null),
      );
      this.recordLog('[applyagent]', `mock ATS ready at http://127.0.0.1:${this.mockPort}`);
    } else if (localMock) {
      this.recordLog('[applyagent]', 'packaged runtime has no mock ATS; starting production backend');
    }

    this.port = await findFreeLoopbackPort();
    const serverArgs = [
      '--host',
      '127.0.0.1',
      '--port',
      String(this.port),
      '--app-data-dir',
      this.dataDir,
    ];
    if (localMock) {
      serverArgs.push('--allow-loopback-jobs');
      if (this.mockPort) {
        serverArgs.push('--discovery-mock-base-url', `http://127.0.0.1:${this.mockPort}`);
      }
    }
    if (process.env.APPLYAGENT_REAL_SITE_PILOT === '1') serverArgs.push('--real-site-pilot');
    if (process.env.APPLYAGENT_HEADED === '1') serverArgs.push('--headed');
    const maxConcurrent = (process.env.APPLYAGENT_MAX_CONCURRENT_TASKS ?? '').trim();
    if (/^[1-8]$/.test(maxConcurrent)) {
      serverArgs.push('--max-concurrent-tasks', maxConcurrent);
    }
    const browserProfile = process.env.APPLYAGENT_BROWSER_PROFILE;
    if (browserProfile && /^[a-z0-9][a-z0-9-]{0,31}$/.test(browserProfile)) {
      serverArgs.push('--browser-profile', browserProfile);
    }
    const browserChannel = (process.env.APPLYAGENT_BROWSER_CHANNEL ?? '').trim().toLowerCase();
    if (browserChannel === 'msedge' || browserChannel === 'chrome') {
      serverArgs.push('--browser-channel', browserChannel);
    }

    const command = this.backendExecutable ?? this.python;
    const args = this.backendExecutable
      ? serverArgs
      : ['-m', 'backend.app.api.server', ...serverArgs];
    const cwd = this.backendExecutable
      ? path.dirname(this.backendExecutable)
      : this.repoRoot;

    this.token = '';
    const child = spawn(command, args, {
      cwd,
      env: buildChildEnv(this.resourcesPath),
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    this.backendChild = child;
    this.pipeLines(child, '[backend]', (line) => {
      const match = TOKEN_RE.exec(line);
      if (match && !this.token) this.token = match[1];
    });
    child.on('exit', (code, signal) => {
      if (!this.stopping) {
        this.recordLog('[backend]', `exited (code=${code ?? 'null'}, signal=${signal ?? 'none'})`);
      }
    });

    const tokenDeadline = Date.now() + 20000;
    while (!this.token) {
      if (child.exitCode !== null) {
        throw new Error(
          `本地后端提前退出（code=${child.exitCode}）。日志：\n${this.recentLogs.join('\n')}`,
        );
      }
      if (Date.now() > tokenDeadline) {
        throw new Error(`本地后端未输出会话令牌。日志：\n${this.recentLogs.join('\n')}`);
      }
      await delay(50);
    }

    try {
      await waitForHealth(
        `http://127.0.0.1:${this.port}/api/v1/health`,
        { Authorization: `Bearer ${this.token}` },
        30000,
        () => (child.exitCode !== null ? `本地后端在就绪前退出（code=${child.exitCode}）` : null),
      );
    } catch (exc) {
      await this.stop();
      throw new Error(`${exc instanceof Error ? exc.message : '本地后端启动失败'}\n${this.recentLogs.join('\n')}`);
    }

    const mockAtsBaseUrl = this.mockPort ? `http://127.0.0.1:${this.mockPort}` : null;
    this.recordLog(
      '[applyagent]',
      `runtime ready backend_pid=${child.pid} backend_port=${this.port} mock_ats_url=${mockAtsBaseUrl ?? 'none'} mode=${mode} backend=${this.backendExecutable ? 'packaged' : 'python'}`,
    );
    const infoFile = process.env.APPLYAGENT_RUNTIME_INFO_FILE;
    if (infoFile) {
      try {
        writeFileSync(
          infoFile,
          JSON.stringify({
            backend_pid: child.pid ?? null,
            backend_port: this.port,
            mock_ats_pid: this.mockChild?.pid ?? null,
            mock_ats_port: this.mockPort,
            mode,
          }),
          'utf-8',
        );
      } catch {
        // diagnostic hook is best-effort only
      }
    }
    return {
      baseUrl: `http://127.0.0.1:${this.port}`,
      token: this.token,
      port: this.port,
      pid: child.pid ?? -1,
      mockAtsBaseUrl,
      mode,
    };
  }

  async stop(): Promise<void> {
    this.stopping = true;
    const mock = this.mockChild;
    const backend = this.backendChild;
    this.mockChild = null;
    this.backendChild = null;
    await Promise.all([terminateProcess(mock), terminateProcess(backend)]);
  }

  killSync(): void {
    this.stopping = true;
    forceKillTree(this.mockChild);
    forceKillTree(this.backendChild);
  }
}
