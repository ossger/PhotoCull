// Unit tests for the worker start helpers. Run: npm --workspace apps/shell test
// (node --test with Node's built-in TypeScript type stripping; Node >= 22.18).
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  HandshakeReader,
  StartupError,
  parseHandshakeLine,
  retry,
  startupFailureMessage,
  withTimeout,
} from "../src/main/workerStartup.ts";

test("parseHandshakeLine accepts the worker's handshake", () => {
  assert.deepEqual(parseHandshakeLine('{"port": 51234, "token": "abc"}\r'), {
    port: 51234,
    token: "abc",
  });
});

test("parseHandshakeLine rejects non-handshake lines", () => {
  for (const line of [
    "",
    "INFO: Created TensorFlow Lite XNNPACK delegate for CPU.",
    "{not json",
    '{"port": 0, "token": "abc"}',
    '{"port": 70000, "token": "abc"}',
    '{"port": "51234", "token": "abc"}',
    '{"port": 51234, "token": ""}',
    '{"port": 51234}',
    "[1, 2]",
  ]) {
    assert.equal(parseHandshakeLine(line), null, line);
  }
});

test("HandshakeReader joins a line split across chunks", () => {
  const r = new HandshakeReader();
  assert.equal(r.feed('{"port": 5'), null);
  assert.equal(r.feed('1234, "tok'), null);
  assert.deepEqual(r.feed('en": "t"}\r\nINFO later\n'), { port: 51234, token: "t" });
  assert.equal(r.rest, "INFO later\n");
  assert.deepEqual(r.skipped, []);
});

test("HandshakeReader skips stdout noise before the handshake", () => {
  const r = new HandshakeReader();
  assert.equal(r.feed("some native banner\n\n"), null);
  assert.deepEqual(r.feed('{"port": 8000, "token": "t"}\n'), { port: 8000, token: "t" });
  assert.deepEqual(r.skipped, ["some native banner"]);
});

test("withTimeout passes a settled value through", async () => {
  assert.equal(await withTimeout(Promise.resolve(7), 1000, "slow"), 7);
  await assert.rejects(withTimeout(Promise.reject(new Error("boom")), 1000, "slow"), /boom/);
});

test("withTimeout rejects a hung promise and calls onTimeout", async () => {
  let fired = false;
  const hung = new Promise<number>(() => {});
  await assert.rejects(
    withTimeout(hung, 10, "no handshake", () => {
      fired = true;
    }),
    /no handshake/,
  );
  assert.equal(fired, true);
});

test("retry succeeds on a later attempt (a slow first launch)", async () => {
  const failures: number[] = [];
  const slept: number[] = [];
  const result = await retry(
    async (n) => {
      if (n === 1) throw new Error("the worker exited before it was ready (code 1)");
      return "ready";
    },
    {
      attempts: 2,
      delayMs: 1500,
      onFailure: (n) => {
        failures.push(n);
      },
      sleep: async (ms) => {
        slept.push(ms);
      },
    },
  );
  assert.equal(result, "ready");
  assert.deepEqual(failures, [1]);
  assert.deepEqual(slept, [1500]);
});

test("retry gives up after the last attempt with every error", async () => {
  let calls = 0;
  const slept: number[] = [];
  await assert.rejects(
    retry(
      async (n) => {
        calls++;
        throw new Error(`fail ${n}`);
      },
      { attempts: 2, delayMs: 5, sleep: async (ms) => void slept.push(ms) },
    ),
    (err: unknown) => {
      assert.ok(err instanceof StartupError);
      assert.equal(err.message, "fail 2");
      assert.equal(err.errors.length, 2);
      return true;
    },
  );
  assert.equal(calls, 2);
  // No pause after the final attempt.
  assert.deepEqual(slept, [5]);
});

test("startupFailureMessage on Windows explains first launch and names the log", () => {
  const msg = startupFailureMessage(new Error("no handshake from the worker within 120 s"), {
    attempts: 2,
    logPath: "C:\\Users\\t\\AppData\\Roaming\\@photocull\\shell\\logs\\worker.log",
    platform: "win32",
  });
  assert.match(msg, /didn't start \(tried 2 times\)/);
  assert.match(msg, /Reason: no handshake from the worker within 120 s/);
  assert.match(msg, /first launch after installing/);
  assert.match(msg, /worker\.log/);
});

test("startupFailureMessage without a log path omits the send-the-log line", () => {
  const msg = startupFailureMessage("boom", { attempts: 1, logPath: null, platform: "darwin" });
  assert.match(msg, /didn't start\./);
  assert.doesNotMatch(msg, /log file/);
  assert.doesNotMatch(msg, /Windows/);
});
