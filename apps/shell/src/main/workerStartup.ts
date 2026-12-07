// Pure helpers for starting the worker sidecar: reading its handshake,
// bounding each step with a timeout, retrying a failed start, and wording the
// error a user sees. No Electron or child_process imports, so the logic is
// unit-tested with `node --test` (apps/shell/test/workerStartup.test.ts).
//
// Why a retry: the first launch of a freshly installed, unsigned Windows build
// is the slow, fragile one. The NSIS installer starts the app the moment its
// files land, while antivirus is still scanning the worker's few hundred
// freshly written DLLs, so that first worker can be very slow or fail outright.
// A second attempt a moment later usually succeeds, which is also what a user
// sees when they simply open the app again.

export interface SidecarHandshake {
  port: number;
  token: string;
}

/** Parse one stdout line as the handshake, or null if it isn't one. */
export function parseHandshakeLine(line: string): SidecarHandshake | null {
  const trimmed = line.trim();
  if (!trimmed.startsWith("{")) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    return null;
  }
  if (parsed == null || typeof parsed !== "object") return null;
  const { port, token } = parsed as Record<string, unknown>;
  if (typeof port !== "number" || !Number.isInteger(port) || port <= 0 || port > 65535) {
    return null;
  }
  if (typeof token !== "string" || token.length === 0) return null;
  return { port, token };
}

/**
 * Accumulates stdout chunks until a handshake line arrives. The worker prints
 * exactly one JSON line, but a native library may write a banner to stdout
 * first; those lines are kept in `skipped` (for the log) instead of failing
 * the start the way a strict first-line parse would.
 */
export class HandshakeReader {
  private buf = "";
  readonly skipped: string[] = [];
  /** Whatever followed the handshake line in the same chunk. */
  rest = "";

  feed(chunk: string): SidecarHandshake | null {
    this.buf += chunk;
    for (;;) {
      const nl = this.buf.indexOf("\n");
      if (nl < 0) return null;
      const line = this.buf.slice(0, nl);
      this.buf = this.buf.slice(nl + 1);
      const hs = parseHandshakeLine(line);
      if (hs) {
        this.rest = this.buf;
        this.buf = "";
        return hs;
      }
      if (line.trim()) this.skipped.push(line.trim());
    }
  }
}

/** Reject with `message` if `p` hasn't settled within `ms`. */
export function withTimeout<T>(
  p: Promise<T>,
  ms: number,
  message: string,
  onTimeout?: () => void,
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => {
      onTimeout?.();
      reject(new Error(message));
    }, ms);
    p.then(
      (v) => {
        clearTimeout(timer);
        resolve(v);
      },
      (err: unknown) => {
        clearTimeout(timer);
        reject(err);
      },
    );
  });
}

export interface RetryOptions {
  /** Total attempts, first one included. */
  attempts: number;
  /** Pause between attempts. */
  delayMs?: number;
  /** Called after each failed attempt (1-based), e.g. to log and clean up. */
  onFailure?: (attempt: number, err: unknown) => void | Promise<void>;
  sleep?: (ms: number) => Promise<void>;
}

/** Thrown when every attempt failed; `errors` holds one per attempt. */
// (No constructor parameter properties in this file: `node --test` runs it
// through Node's type stripping, which only accepts erasable syntax.)
export class StartupError extends Error {
  readonly errors: unknown[];
  constructor(errors: unknown[]) {
    super(errorText(errors[errors.length - 1]));
    this.name = "StartupError";
    this.errors = errors;
  }
}

export async function retry<T>(
  attempt: (n: number) => Promise<T>,
  opts: RetryOptions,
): Promise<T> {
  const sleep = opts.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
  const errors: unknown[] = [];
  for (let n = 1; n <= opts.attempts; n++) {
    try {
      return await attempt(n);
    } catch (err) {
      errors.push(err);
      await opts.onFailure?.(n, err);
      if (n < opts.attempts && opts.delayMs) await sleep(opts.delayMs);
    }
  }
  throw new StartupError(errors);
}

export function errorText(err: unknown): string {
  if (err instanceof Error) return err.message;
  return String(err);
}

/** The body of the dialog shown when the worker could not be started. */
export function startupFailureMessage(
  err: unknown,
  opts: { attempts: number; logPath: string | null; platform: string },
): string {
  const tried = opts.attempts > 1 ? ` (tried ${opts.attempts} times)` : "";
  const lines = [
    `PhotoCull's image worker didn't start${tried}.`,
    "",
    `Reason: ${errorText(err)}`,
    "",
  ];
  if (opts.platform === "win32") {
    lines.push(
      "The first launch after installing can be slow or fail while Windows " +
        "security scans the app. Open PhotoCull again; it usually starts " +
        "normally the second time.",
    );
  } else {
    lines.push("Try opening PhotoCull again.");
  }
  if (opts.logPath) {
    lines.push("", "If it keeps happening, please send this log file:", opts.logPath);
  }
  return lines.join("\n");
}
