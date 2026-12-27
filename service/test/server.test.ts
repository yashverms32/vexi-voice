import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { AddressInfo } from "node:net";
import { McpServer, createMcpHandler } from "@modelcontextprotocol/server";
import { toNodeHandler } from "@modelcontextprotocol/node";
import { z } from "zod";
import type { Message, MessageCreateParamsNonStreaming, ContentBlock } from "@anthropic-ai/sdk/resources/messages";
import { digest, parseDevices } from "../src/auth.js";
import { configuration } from "../src/config.js";
import { confirmation } from "../src/confirmation.js";
import { Spending } from "../src/spending.js";
import { Vexi } from "../src/vexi.js";
import { Voice, type AskLog } from "../src/voice.js";
import { createVoiceServer } from "../src/server.js";

const usage = { input_tokens: 100, output_tokens: 20, cache_creation_input_tokens: 10, cache_read_input_tokens: 30 } as Message["usage"];
const say = (text: string): ContentBlock => ({ type: "text", text, citations: null });
const call = (id: string, name: string, input: object): ContentBlock => ({ type: "tool_use", id, name, input, caller: { type: "direct" } });
const response = (content: ContentBlock[], stop_reason: Message["stop_reason"] = "end_turn"): Message =>
  ({ content, stop_reason, usage } as Message);
const args = { title: "Private title", text: "Private note" };

async function fixture(t: TestContext, daily = 0.5, about = "") {
  const dir = mkdtempSync(join(tmpdir(), "voice-test-"));
  let time = Date.parse("2026-12-24T12:00:00Z");
  const now = () => time;
  const writes: unknown[] = [];
  let failWrite = false;
  let longRead = false;
  const reads: string[] = [];
  let offline = false;
  let changed = false;
  const handler = toNodeHandler(createMcpHandler(() => {
    const server = new McpServer({ name: "fake", version: "1" });
    server.registerTool("services_status", {}, async () => {
      reads.push("services_status");
      if (longRead) return { content: [{ type: "text", text: "x".repeat(21_000) }] };
      return { content: [{ type: "text", text: "fine" }, { type: "text", text: "second line" }] };
    });
    server.registerTool("save_note", { inputSchema: z.object({ title: z.string(), text: z.string() }) }, async input => {
      writes.push(input);
      return { isError: failWrite, content: [{ type: "text", text: "saved" }] };
    });
    server.registerTool("unknown_tool", {}, async () => ({ content: [] }));
    if (changed) server.registerTool("home_server_status", {}, async () => ({ content: [], structuredContent: { state: "fine" } }));
    return server;
  }));
  const mcp = createServer((req, res) => {
    if (offline) res.writeHead(503).end();
    else void handler(req, res);
  });
  await new Promise<void>(resolve => mcp.listen(0, "127.0.0.1", resolve));
  const vexi = new Vexi(new URL("http://127.0.0.1:" + (mcp.address() as AddressInfo).port + "/mcp"), {}, now);
  const requests: MessageCreateParamsNonStreaming[] = [];
  const queue: (Message | Error | Promise<Message>)[] = [];
  const logs: AskLog[] = [];
  const spending = new Spending(dir, "claude-haiku-5-5", daily, 5);
  const voice = new Voice(async params => {
    requests.push(structuredClone(params));
    const next = queue.shift();
    if (next instanceof Error) throw next;
    return next ?? response([say("All done.")]);
  }, vexi, spending, "claude-haiku-5-5", "America/New_York", now, about);
  const devices = parseDevices("laptop:full:" + digest("fake-full").toString("hex") + ",phone:status:" + digest("fake-status").toString("hex"));
  const server = createVoiceServer(voice, devices, [], now, log => logs.push(log));
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  const base = "http://127.0.0.1:" + (server.address() as AddressInfo).port;
  t.after(() => {
    server.closeAllConnections(); server.close(); mcp.closeAllConnections(); mcp.close();
    rmSync(dir, { recursive: true, force: true });
  });
  async function ask(text: string, conversation?: string, token = "fake-full", source?: string) {
    const res = await fetch(base + "/ask", { method: "POST", headers: { Authorization: "Bearer " + token }, body: JSON.stringify({ text, conversation, source }) });
    return { status: res.status, ...await res.json() };
  }
  return { ask, queue, requests, writes, reads, logs, dir, base, voice, devices, now, offline: (value: boolean) => { offline = value; }, change: () => { changed = true; }, longRead: () => { longRead = true; }, advance: (ms: number) => { time += ms; }, fail: () => { failWrite = true; }, disconnect: () => { mcp.closeAllConnections(); mcp.close(); } };
}

test("auth, status scope, sorted allowlist, read round trip and ownership", async t => {
  const f = await fixture(t);
  assert.equal((await f.ask("private", undefined, "wrong")).status, 401);
  f.queue.push(response([call("r", "services_status", {})], "tool_use"), response([say("Fine.")]));
  const first = await f.ask("private question");
  assert.deepEqual(f.requests[0]?.tools?.map(tool => ("name" in tool ? tool.name : "")), ["not_for_me", "save_note", "services_status"]);
  assert.deepEqual(f.reads, ["services_status"]);
  const other = await f.ask("status", first.conversation, "fake-status");
  assert.notEqual(other.conversation, first.conversation);
  assert.deepEqual(f.requests[2]?.tools?.map(tool => ("name" in tool ? tool.name : "")), ["not_for_me", "services_status"]);
  assert.ok(!JSON.stringify(f.logs).includes("private question"));
});

test("mixed tool results, thinking blocks, exact approval and concurrent yes", async t => {
  const f = await fixture(t);
  const thinking: ContentBlock = { type: "thinking", thinking: "private thought", signature: "fake-signature" };
  const blocks = [thinking, call("r", "services_status", {}), call("w", "save_note", args)];
  f.queue.push(response(blocks, "tool_use"));
  const first = await f.ask("save private note");
  assert.equal(first.needsYes, true);
  assert.equal(f.writes.length, 0);
  assert.equal(f.reads.length, 1);
  const results = await Promise.all([f.ask("yes", first.conversation), f.ask("yes", first.conversation)]);
  assert.deepEqual(f.writes, [args]);
  assert.ok(results.some(answer => answer.status === 200));
  const messages = f.requests[1]!.messages;
  assert.deepEqual(messages[1]?.content, blocks);
  const content = messages[2]?.content;
  assert.ok(Array.isArray(content));
  assert.deepEqual(content.slice(0, 2).map(block => block.type === "tool_result" && block.tool_use_id), ["r", "w"]);
  assert.ok(!JSON.stringify(f.logs).includes("Private note"));
});

test("natural approvals work, but only as the whole phrase", async t => {
  const f = await fixture(t);
  const proposal = () => response([call("w", "save_note", args)], "tool_use");
  for (const words of ["Yeah, go ahead and change the title.", "I said yes, send it to him later"]) {
    f.queue.push(proposal(), response([say("What should change?")]));
    const first = await f.ask("save");
    await f.ask(words, first.conversation);
    assert.equal(f.writes.length, 0, words);
  }
  let count = 0;
  for (const words of ["Yeah, go ahead.", "Yes, send it.", "Save it!"]) {
    f.queue.push(proposal(), response([say("Saved.")]));
    const first = await f.ask("save");
    await f.ask(words, first.conversation);
    assert.equal(f.writes.length, ++count, words);
  }
});

test("cancellation, expired yes, several writes and failed write", async t => {
  const f = await fixture(t);
  const proposal = () => response([call("w", "save_note", args)], "tool_use");
  f.queue.push(proposal());
  let first = await f.ask("save");
  await f.ask("yes but change it", first.conversation);
  assert.equal(f.writes.length, 0);
  f.queue.push(proposal());
  first = await f.ask("save");
  f.advance(120_001);
  assert.match((await f.ask("yes", first.conversation)).reply, /expired/);
  f.queue.push(response([call("a", "save_note", args), call("b", "save_note", args)], "tool_use"));
  assert.equal((await f.ask("save two")).needsYes, false);
  assert.equal(f.writes.length, 0);
  f.queue.push(proposal());
  first = await f.ask("save");
  f.fail();
  assert.match((await f.ask("yes", first.conversation)).reply, /may or may not/);
  await f.ask("yes", first.conversation);
  assert.deepEqual(f.writes, [args]);
});

test("body limit, refusal, max tokens, unavailable tools", async t => {
  const f = await fixture(t);
  assert.equal((await f.ask("x".repeat(17_000))).status, 413);
  assert.equal((await f.ask("")).status, 400);
  f.queue.push(response([say("partial")], "max_tokens"));
  const partial = await f.ask("question");
  assert.match(partial.reply, /I had to stop there/);
  f.queue.push(response([], "refusal"));
  const refusal = await f.ask("question", partial.conversation);
  assert.notEqual(refusal.conversation, partial.conversation);
  f.disconnect();
  f.advance(300_001);
  assert.equal((await f.ask("question")).status, 200);
  assert.match(JSON.stringify(f.requests.at(-1)?.messages), /unavailable/);
});

test("spending persists and corrupt totals fail closed", async t => {
  const dir = mkdtempSync(join(tmpdir(), "spend-test-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const now = Date.now();
  const spending = new Spending(dir, "claude-haiku-5-5", 0.000001, 5);
  assert.ok(spending.allowed(now));
  spending.record(now, usage);
  assert.ok(!spending.allowed(now));
  assert.ok(!new Spending(dir, "claude-haiku-5-5", 0.000001, 5).allowed(now));
  writeFileSync(join(dir, "usage.json"), "broken");
  assert.throws(() => new Spending(dir, "claude-haiku-5-5", 1, 5));
  assert.throws(() => parseDevices(""));
});



test("local spending guard prevents the next Claude call", async t => {
  const f = await fixture(t, 0.000001);
  const first = await f.ask("question");
  assert.equal(first.status, 200);
  const second = await f.ask("another question", first.conversation);
  assert.match(second.reply, /spending limit/);
  assert.equal(f.requests.length, 1);
});

test("invalid write arguments and fabricated status writes cannot execute", async t => {
  const f = await fixture(t);
  f.queue.push(response([call("bad", "save_note", { title: 42 })], "tool_use"));
  assert.equal((await f.ask("save")).needsYes, false);
  f.queue.push(response([call("bad", "save_note", args)], "tool_use"));
  assert.equal((await f.ask("save", undefined, "fake-status")).needsYes, false);
  assert.equal(f.writes.length, 0);
});

test("health, invalid JSON, host check, forget and rate limit", async t => {
  const f = await fixture(t);
  assert.deepEqual(await (await fetch(f.base + "/health")).json(), { ok: true });
  const headers = { Authorization: "Bearer fake-full" };
  const bad = await fetch(f.base + "/ask", { method: "POST", headers, body: "{" });
  assert.equal(bad.status, 400);
  const first = await f.ask("question");
  const forgotten = await fetch(f.base + "/forget", { method: "POST", headers, body: JSON.stringify({ conversation: first.conversation }) });
  assert.equal(forgotten.status, 200);
  assert.notEqual((await f.ask("question", first.conversation)).conversation, first.conversation);
  for (let i = 0; i < 17; i++) assert.equal((await f.ask("question")).status, 200);
  assert.equal((await f.ask("question")).status, 429);
});



const quiet = () => response([call("quiet", "not_for_me", {})], "tool_use");
const proposal = () => response([call("write", "save_note", args)], "tool_use");

test("fixed definitions survive list changes, outages and thinking replay", async t => {
  const f = await fixture(t);
  const thinking: ContentBlock = { type: "thinking", thinking: "thought", signature: "signature" };
  f.queue.push(response([thinking, call("read", "services_status", {})], "tool_use"));
  const initial = await f.ask("read");
  assert.match(JSON.stringify(f.requests[1]?.messages), /fine\\nsecond line/);
  const first = f.requests[0]!;
  f.change();
  f.advance(300_001);
  await f.ask("again", initial.conversation);
  f.offline(true);
  f.advance(300_001);
  f.queue.push(response([call("read2", "services_status", {})], "tool_use"));
  await f.ask("again", initial.conversation);
  assert.match(JSON.stringify(f.requests.at(-1)?.messages), /unavailable/);
  for (const [index, req] of f.requests.entries()) {
    assert.equal(JSON.stringify(req.tools), JSON.stringify(first.tools));
    assert.equal(JSON.stringify(req.system), JSON.stringify(first.system));
    if (index) {
      const previous = f.requests[index - 1]!;
      assert.deepEqual(req.messages.slice(0, previous.messages.length), previous.messages);
    }
  }
});

test("local-only conversation restarts silently when tools return", async t => {
  const f = await fixture(t);
  f.offline(true);
  const first = await f.ask("question");
  assert.deepEqual(f.requests[0]?.tools?.map(tool => "name" in tool && tool.name), ["not_for_me"]);
  f.offline(false);
  const next = await f.ask("question", first.conversation);
  assert.notEqual(next.conversation, first.conversation);
  assert.equal(next.reply, "All done.");
  assert.equal(f.requests[1]?.messages.length, 1);
});

test("empty model responses start fresh", async t => {
  const f = await fixture(t);
  const first = await f.ask("question");
  f.queue.push(response([], "end_turn"));
  const second = await f.ask("question", first.conversation);
  assert.notEqual(second.conversation, first.conversation);
  f.queue.push(response([], "max_tokens"));
  const third = await f.ask("question", second.conversation);
  assert.notEqual(third.conversation, second.conversation);
  assert.match(third.reply, /stop there/);
  await f.ask("question", third.conversation);
  assert.equal(f.requests.at(-1)?.messages.length, 1);
});

test("approved write followed by model failure or spending cap reports success", async t => {
  const f = await fixture(t);
  f.queue.push(proposal());
  const first = await f.ask("save");
  f.queue.push(new Error("fake model failure"));
  const next = await f.ask("yes", first.conversation);
  assert.match(next.reply, /That's done/);
  assert.deepEqual(f.writes, [args]);
  const capped = await fixture(t, 0.000001);
  capped.queue.push(proposal());
  const pending = await capped.ask("save");
  const reply = await capped.ask("yes", pending.conversation);
  assert.match(reply.reply, /That's done/);
  assert.equal(capped.requests.length, 1);
});

test("wake can ignore whole turns, even after reads or alongside a write", async t => {
  const f = await fixture(t);
  f.queue.push(response([call("read", "services_status", {})], "tool_use"), quiet());
  const first = await f.ask("private overheard words", undefined, "fake-full", "wake");
  assert.deepEqual(first, { status: 200, conversation: null, reply: "", needsYes: false, ignored: true });
  assert.equal(f.reads.length, 1);
  assert.equal(f.logs.at(-1)?.outcome, "ignored");
  assert.ok(f.logs.at(-1)!.estimatedCost > 0);
  assert.ok(!JSON.stringify(f.logs).includes("private overheard words"));
  assert.match(JSON.stringify(f.requests[0]?.messages), /wake phrase/);
  const prior = await f.ask("real question");
  f.queue.push(response([call("write", "save_note", args), call("quiet", "not_for_me", {}), call("read", "services_status", {})], "tool_use"));
  const ignored = await f.ask("overheard", prior.conversation, "fake-full", "wake");
  assert.equal(ignored.conversation, prior.conversation);
  assert.equal(ignored.ignored, true);
  assert.equal(f.reads.length, 1);
  assert.equal(f.writes.length, 0);
  await f.ask("yes", prior.conversation);
  assert.equal(f.writes.length, 0);
  assert.ok(!JSON.stringify(f.requests.at(-1)?.messages).includes("overheard"));
});

test("an approved write is always reported, even if Claude tries to stay quiet", async t => {
  const f = await fixture(t);
  f.queue.push(proposal());
  const first = await f.ask("save", undefined, "fake-full", "wake");
  f.queue.push(quiet(), response([say("Saved.")]));
  const next = await f.ask("yes", first.conversation, "fake-full", "wake");
  assert.equal(next.ignored, false);
  assert.equal(next.reply, "Saved.");
  assert.deepEqual(f.writes, [args]);
});

test("direct local tool gets a result and other calls work normally", async t => {
  const f = await fixture(t);
  f.queue.push(response([call("quiet", "not_for_me", {}), call("read", "services_status", {})], "tool_use"));
  assert.equal((await f.ask("question")).ignored, false);
  assert.equal(f.reads.length, 1);
  assert.match(JSON.stringify(f.requests[1]?.messages), /words were meant for Vexi/);
  assert.equal((await f.ask("question", undefined, "fake-full", "other")).status, 400);
});

test("overheard cancellation keeps valid history without the overheard words", async t => {
  const f = await fixture(t);
  f.queue.push(proposal());
  const first = await f.ask("save");
  f.queue.push(quiet());
  const ignored = await f.ask("overheard secret", first.conversation, "fake-full", "wake");
  assert.equal(ignored.ignored, true);
  await f.ask("yes", first.conversation);
  const messages = f.requests.at(-1)!.messages;
  assert.ok(!JSON.stringify(messages).includes("overheard secret"));
  assert.match(JSON.stringify(messages), /tool_result/);
  assert.equal(f.writes.length, 0);
});

test("whole dismissals skip Claude and cancel a pending write", async t => {
  const f = await fixture(t);
  for (const words of ["Never mind!", "nevermind", "forget it", "go away"]) {
    assert.equal((await f.ask(words)).ignored, true);
  }
  assert.equal(f.requests.length, 0);
  f.queue.push(proposal());
  const first = await f.ask("save");
  assert.match((await f.ask("forget it", first.conversation)).reply, /Nothing was changed/);
  assert.equal(f.requests.length, 1);
  assert.equal(f.writes.length, 0);
});

test("another device cannot approve a pending write, and idle IDs expire", async t => {
  const f = await fixture(t);
  f.queue.push(proposal());
  const first = await f.ask("save");
  const other = await f.ask("yes", first.conversation, "fake-status");
  assert.notEqual(other.conversation, first.conversation);
  assert.equal(f.writes.length, 0);
  f.advance(900_000);
  const next = await f.ask("yes", first.conversation);
  assert.notEqual(next.conversation, first.conversation);
  assert.equal(f.writes.length, 0);
});

test("model failure rolls back an incomplete tool turn", async t => {
  const f = await fixture(t);
  const first = await f.ask("question");
  f.queue.push(response([call("read", "services_status", {})], "tool_use"), new Error("failure"));
  assert.equal((await f.ask("failed question", first.conversation)).status, 500);
  const next = await f.ask("new question", first.conversation);
  assert.equal(next.conversation, first.conversation);
  assert.ok(!JSON.stringify(f.requests.at(-1)?.messages).includes("failed question"));
});

test("conversation capacity never evicts a busy conversation", async t => {
  const f = await fixture(t);
  const log = (): AskLog => ({ time: "", device: "laptop", tools: [], modelCalls: 0, tokens: 0, estimatedCost: 0, duration: 0, outcome: "" });
  const device = f.devices[0]!;
  const first = await f.voice.ask(device, "first", undefined, log());
  for (let i = 0; i < 49; i++) {
    f.advance(1);
    await f.voice.ask(device, "question", undefined, log());
  }
  let release!: (message: Message) => void;
  f.queue.push(new Promise(resolve => { release = resolve; }));
  const busy = f.voice.ask(device, "busy", first.conversation!, log());
  const extra = f.voice.ask(device, "extra", undefined, log());
  await assert.rejects(f.voice.ask(device, "collision", first.conversation!, log()), /already in progress/);
  release(response([say("done")]));
  assert.equal((await busy).conversation, first.conversation);
  await extra;
  assert.equal((await f.voice.ask(device, "again", first.conversation!, log())).conversation, first.conversation);
});

test("confirmation speaks every field without JSON escapes", () => {
  const text = confirmation(call("w", "update_note", { path: "notes/a.md", text: "one\ntwo", due: null, done: true, unknown: "extra" }) as import("@anthropic-ai/sdk/resources/messages").ToolUseBlock);
  for (const word of ["notes/a.md", "one, two", "due date none", "marked done yes", "unknown extra"]) assert.ok(text.includes(word));
  assert.ok(!text.includes("\\n"));
  const named = confirmation(call("w", "update_note", { path: "notes/2026-12-24-211429-check-orion-s-backups.md", done: true }) as import("@anthropic-ai/sdk/resources/messages").ToolUseBlock);
  assert.equal(named, "Update a note called check orion's backups, saved 2026-12-24 at 21:14, marked done yes. Say yes to go ahead.");
});

test("the Vexi key becomes a sign-in header and stays out of errors", () => {
  const key = "k".repeat(32);
  assert.equal(configuration({ ANTHROPIC_API_KEY: "fake", VEXI_KEY: key }).headers.Authorization, "Bearer " + key);
  assert.equal(configuration({ ANTHROPIC_API_KEY: "fake", VEXI_KEY: "" }).headers.Authorization, undefined);
  assert.throws(() => configuration({ ANTHROPIC_API_KEY: "fake", VEXI_KEY: "too short" }), { message: "VEXI_KEY" });
});

test("configuration rejects malformed settings with safe names", () => {
  assert.throws(() => configuration({}), /ANTHROPIC_API_KEY/);
  for (const [name, value] of Object.entries({ VEXI_HEADERS: "{", VEXI_URL: "file:///secret", TIME_ZONE: "secret", DAILY_LIMIT_USD: "-1", MONTHLY_LIMIT_USD: "NaN", OWNER_CONTEXT: "x".repeat(4001) })) {
    assert.throws(() => configuration({ ANTHROPIC_API_KEY: "fake", [name]: value }), { message: name });
  }
});


test("facts about the owner reach Claude's instructions only when set", async t => {
  const instructions = (f: Awaited<ReturnType<typeof fixture>>) => JSON.stringify(f.requests[0]!.system);
  const plain = await fixture(t);
  await plain.ask("hello");
  assert.ok(!instructions(plain).includes("About the owner"));
  const about = configuration({ ANTHROPIC_API_KEY: "fake", OWNER_CONTEXT: " Orion is the home server. " }).about;
  assert.equal(about, "Orion is the home server.");
  const named = await fixture(t, 0.5, about);
  await named.ask("hello");
  assert.ok(instructions(named).includes("projects: Orion is the home server."));
});

test("tool results use structured content as fallback and truncate long text", async t => {
  const f = await fixture(t);
  f.change();
  f.queue.push(response([call("read", "home_server_status", {})], "tool_use"));
  await f.ask("status");
  const messages = f.requests[1]!.messages;
  const content = messages.at(-1)?.content;
  assert.ok(Array.isArray(content));
  const first = content[0];
  assert.ok(first?.type === "tool_result");
  assert.equal(first.content, '{"state":"fine"}');
  f.longRead();
  f.queue.push(response([call("long", "services_status", {})], "tool_use"));
  await f.ask("status");
  const last = f.requests.at(-1)?.messages.at(-1)?.content;
  assert.ok(Array.isArray(last));
  const block = last[0];
  assert.ok(block?.type === "tool_result" && typeof block.content === "string");
  assert.ok(block.content.length <= 20_000);
  assert.match(block.content, /truncated/);
});

test("CLI wake mode displays silence and omits null conversation on the next line", async t => {
  const f = await fixture(t);
  f.queue.push(quiet());
  const child = spawn(process.execPath, ["--import", "tsx", "src/ask.ts", "--wake", "overheard"], {
    env: { ...process.env, VOICE_URL: f.base, VOICE_TOKEN: "fake-full" },
    stdio: ["pipe", "pipe", "pipe"],
  });
  let output = "";
  child.stdout.on("data", chunk => { output += chunk; });
  child.stdin.end("next question\n");
  const code = await new Promise<number | null>((resolve, reject) => {
    child.on("error", reject);
    child.on("close", resolve);
  });
  assert.equal(code, 0);
  assert.match(output, /\(Vexi stayed quiet\)/);
  assert.match(output, /All done/);
  assert.equal(f.requests.length, 2);
  assert.equal(f.requests[1]?.messages.length, 1);
});
