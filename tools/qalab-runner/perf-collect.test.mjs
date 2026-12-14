import { test } from "node:test";
import assert from "node:assert/strict";
import { collectorDirectory, decimate, pollPerfOnce, runPerfdog } from "./perf-collect.mjs";
import { macResourceSample } from "./nami-perfdog.mjs";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

test("decimate 不足 keep 全保留、按 t 升序", () => {
  const s = [
    { metric: "cpu", t: 3, v: 1 },
    { metric: "cpu", t: 1, v: 2 },
    { metric: "mem", t: 2, v: 3 },
  ];
  const out = decimate(s, 2000);
  assert.equal(out.length, 3);
  assert.deepEqual(out.map((x) => x.t), [1, 2, 3]);
});

test("decimate 超过 keep 每组抽到 keep 点", () => {
  const s = [];
  for (let i = 0; i < 5000; i++) s.push({ metric: "cpu", t: i, v: i });
  for (let i = 0; i < 100; i++) s.push({ metric: "fps", t: i, v: i });
  const out = decimate(s, 2000);
  assert.equal(out.filter((x) => x.metric === "cpu").length, 2000);
  assert.equal(out.filter((x) => x.metric === "fps").length, 100);
});

// ---- pollPerfOnce 编排(桩 api + 桩 runPerfdog,不真跑 perfdog) ----
function makeCtx(routes, calls) {
  const api = async (method, path, body) => {
    calls.push(`${method} ${path}`);
    const key = `${method} ${path.split("?")[0]}`;
    const r = routes[key];
    return typeof r === "function" ? r(body) : r;
  };
  return { api, log: () => {}, RUNNER_ID: "win-01", PERFDOG_DIR: ".", SESSIONS_DIR: "./sessions", REPORT_SET_ID: null };
}

test("pollPerfOnce 空队列直接返回、不认领", async () => {
  const calls = [];
  const ctx = makeCtx({ "GET /api/perf/queue": [] }, calls);
  await pollPerfOnce(ctx, { runPerfdog: async () => ({ code: 0, dir: null }) });
  assert.deepEqual(calls, ["GET /api/perf/queue?runner=win-01&limit=5"]);
});

test("pollPerfOnce 认领长监控→采集→成功回传", async () => {
  const calls = [];
  let patchBody = null;
  const routes = {
    "GET /api/perf/queue": [{ run_id: 7, scenario: "长监控", variant: "v1", duration: "40s" }],
    "POST /api/perf/queue/7/claim": {},
    "PATCH /api/perf/queue/7/prompt": { status: "running", signal_seq: 0 },
    "PATCH /api/perf/queue/7": (body) => { patchBody = body; return {}; },
  };
  const ctx = makeCtx(routes, calls);
  // dir 非 null → _readSession 桩生效,走成功回传路径(而非 dir=null 的 failed 兜底)
  const stubRun = async () => ({ code: 0, dir: "./sessions/s7" });
  await pollPerfOnce(
    { ...ctx, _readSession: () => ({ meta: { outcome: "ok", scenario: "长监控", variant: "v1" }, samples: [], events: [] }) },
    { runPerfdog: stubRun },
  );
  assert.ok(calls.includes("POST /api/perf/queue/7/claim?runner=win-01"));
  assert.ok(calls.some((c) => c.startsWith("PATCH /api/perf/queue/7?runner=win-01")));
  assert.equal(patchBody.outcome, "ok");
});

test("macOS 按 .app 匹配主进程和辅助进程，不计其他安装或同名无关进程", () => {
  const executable = "/Applications/纳米 Work.app/Contents/MacOS/Namiwork";
  const text = [
    " 12.0 10240 " + executable,
    "  8.0  5120 /Applications/纳米 Work.app/Contents/Frameworks/Nami Helper.app/Contents/MacOS/Nami Helper",
    " 40.0  2000 /Applications/Other.app/Contents/MacOS/Namiwork",
    " 80.0  1000 /Users/test/Namiwork.app/Contents/MacOS/Namiwork",
  ].join("\n");
  assert.deepEqual(macResourceSample(text, 4, {executable}), {cpuPct: 5, memMB: 15, procCount: 2});
  assert.deepEqual(macResourceSample(text, 4, {names: ["Other"]}), {cpuPct: 10, memMB: 2, procCount: 1});
  assert.deepEqual(macResourceSample(text, 4, {executable: "/no.app"}), {procCount: 0});
  assert.deepEqual(macResourceSample(text, 4), {cpuPct: 25, memMB: 16, procCount: 3});
});

test("复用当前 Node，路径含空格及中文，不再依赖 PATH 或旧 session", async (t) => {
  const root = mkdtempSync(join(tmpdir(), "qalab 采集 "));
  t.after(() => rmSync(root, {recursive: true, force: true}));
  const ctx = {PERFDOG_DIR:root, SESSIONS_DIR:join(root,"sessions")};
  const old = join(ctx.SESSIONS_DIR, "old");
  mkdirSync(old, {recursive:true});
  const script = join(root, "nami-perfdog.mjs");
  const run = () => runPerfdog(ctx, [], new Set([old]), 1, false);
  await assert.rejects(run, /缺少/);
  writeFileSync(script, "process.exit(1)");
  await assert.rejects(run, /退出异常/);
  writeFileSync(script, "process.exit(0)");
  await assert.rejects(run, /新采集/);
  writeFileSync(script, 'import {mkdirSync} from "node:fs"; mkdirSync("sessions/new")');
  assert.equal(collectorDirectory(root, "missing"), root);
  assert.equal(collectorDirectory(tmpdir(), root), root);
  const prev = process.env.PATH;
  try {
    process.env.PATH = root;
    assert.equal((await run()).dir, join(ctx.SESSIONS_DIR,"new"));
  } finally { process.env.PATH = prev; }
});
