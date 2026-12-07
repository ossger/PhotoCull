// Spawn and manage the Python FastAPI sidecar.
//
// In dev we shell out to `python -m photocull.server`. In a packaged build the
// sidecar is bundled as a PyInstaller one-folder under resources/worker — the
// `--print-handshake` flag is the same so the shell code below is identical.

import { spawn, ChildProcessWithoutNullStreams } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { app } from "electron";
import {
  HandshakeReader,
  withTimeout,
  type SidecarHandshake,
} from "./workerStartup";

export type { SidecarHandshake };

/** Receives every worker output line and lifecycle event (the log file). */
export type SidecarLog = (line: string) => void;

export class Sidecar {
  private proc: ChildProcessWithoutNullStreams | null = null;
  private handshake: SidecarHandshake | null = null;

  constructor(private readonly log: SidecarLog = () => {}) {}

  /**
   * One start attempt: spawn the worker and wait up to `handshakeTimeoutMs`
   * for its handshake line. On failure the process is killed, so the caller
   * can simply try again (main.ts retries once).
   */
  async start(handshakeTimeoutMs: number): Promise<SidecarHandshake> {
    this.stop();
    const { cmd, args, cwd } = this.resolveCommand();
    this.log(`starting worker: ${cmd}`);
    const startedAt = Date.now();
    const proc = spawn(cmd, args, {
      cwd,
      env: { ...process.env, PYTHONUNBUFFERED: "1" },
      windowsHide: true,
    });
    this.proc = proc;

    proc.stderr.on("data", (b: Buffer) => {
      process.stderr.write(`[worker] ${b}`);
      this.logChunk(b);
    });
    proc.on("exit", (code, sig) => {
      console.error(`[worker] exited code=${code} signal=${sig}`);
      this.log(`worker exited code=${code} signal=${sig}`);
      if (this.proc === proc) {
        this.proc = null;
        this.handshake = null;
      }
    });

    try {
      this.handshake = await withTimeout(
        this.readHandshake(proc),
        handshakeTimeoutMs,
        `no handshake from the worker within ${Math.round(handshakeTimeoutMs / 1000)} s`,
      );
    } catch (err) {
      this.log(`worker start failed after ${Date.now() - startedAt} ms: ${err}`);
      this.stop();
      throw err;
    }
    this.log(`worker handshake after ${Date.now() - startedAt} ms (port ${this.handshake.port})`);
    return this.handshake;
  }

  stop(): void {
    if (this.proc && !this.proc.killed) {
      this.proc.kill();
    }
    this.proc = null;
    this.handshake = null;
  }

  get info(): SidecarHandshake | null {
    return this.handshake;
  }

  private logChunk(b: Buffer): void {
    for (const line of b.toString("utf8").split(/\r?\n/)) {
      if (line.trim()) this.log(`[worker] ${line}`);
    }
  }

  // The sidecar prints one JSON line {port, token} on stdout once bound.
  private readHandshake(proc: ChildProcessWithoutNullStreams): Promise<SidecarHandshake> {
    return new Promise((resolve, reject) => {
      const reader = new HandshakeReader();
      let settled = false;
      const onData = (chunk: Buffer) => {
        const hs = reader.feed(chunk.toString("utf8"));
        for (const line of reader.skipped.splice(0)) {
          this.log(`[worker stdout before handshake] ${line}`);
        }
        if (!hs) return;
        settled = true;
        proc.stdout.off("data", onData);
        if (reader.rest) process.stdout.write(`[worker] ${reader.rest}`);
        // Send the rest of stdout to the console and the log.
        proc.stdout.on("data", (b: Buffer) => {
          process.stdout.write(`[worker] ${b}`);
          this.logChunk(b);
        });
        resolve(hs);
      };
      proc.stdout.on("data", onData);
      proc.on("error", (err) => {
        if (!settled) {
          settled = true;
          reject(new Error(`could not launch the worker: ${err.message}`));
        }
      });
      proc.on("exit", (code, sig) => {
        if (!settled) {
          settled = true;
          reject(new Error(`the worker exited before it was ready (code ${code}, signal ${sig})`));
        }
      });
    });
  }

  private resolveCommand(): { cmd: string; args: string[]; cwd: string } {
    const baseArgs = ["--host", "127.0.0.1", "--port", "0", "--print-handshake"];
    if (app.isPackaged) {
      // PyInstaller one-folder build, see packaging/ scripts.
      const bin =
        process.platform === "win32"
          ? "photocull-worker.exe"
          : "photocull-worker";
      return {
        cmd: path.join(process.resourcesPath, "worker", bin),
        args: baseArgs,
        cwd: path.join(process.resourcesPath, "worker"),
      };
    }
    return {
      cmd: resolvePython(),
      args: ["-m", "photocull.server", ...baseArgs],
      cwd: path.resolve(__dirname, "../../worker"),
    };
  }
}

// Find the Python interpreter to run the sidecar with.
// Priority:
//   1. $PYTHON environment override (explicit user choice)
//   2. A `.venv` (or `venv`) next to the repo root — what `pip install -e
//      apps/worker` would have populated
//   3. Try PATH lookups via standard names. Important: Node's `spawn` on
//      Windows does NOT add `.exe` or search PATH, so we resolve to an
//      absolute path here.
function resolvePython(): string {
  if (process.env.PYTHON && fs.existsSync(process.env.PYTHON)) {
    return process.env.PYTHON;
  }

  const isWin = process.platform === "win32";
  const exe = isWin ? "python.exe" : "python3";
  const venvBin = isWin ? "Scripts" : "bin";

  // Walk up from this file looking for a venv. __dirname in dev is roughly
  // apps/shell/dist-electron, so check 1-4 levels up.
  let here = __dirname;
  for (let i = 0; i < 5; i++) {
    for (const venvName of [".venv", "venv"]) {
      const candidate = path.join(here, venvName, venvBin, exe);
      if (fs.existsSync(candidate)) return candidate;
    }
    here = path.dirname(here);
  }

  // Fall back to PATH lookup. On Windows we walk PATH manually because
  // spawn() won't.
  if (isWin) {
    const paths = (process.env.PATH ?? "").split(path.delimiter);
    for (const name of ["python.exe", "python3.exe", "py.exe"]) {
      for (const dir of paths) {
        if (!dir) continue;
        const candidate = path.join(dir, name);
        if (fs.existsSync(candidate)) return candidate;
      }
    }
    throw new Error(
      "Could not find python.exe. Create a venv with `python -m venv .venv` " +
        "at the repo root and `pip install -e apps/worker`, or set the PYTHON " +
        "environment variable to a python executable.",
    );
  }
  // POSIX: spawn() does find executables on PATH.
  return process.env.PYTHON ?? "python3";
}
