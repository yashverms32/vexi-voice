import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { z } from "zod";
import { authenticate, type Device } from "./auth.js";
import { Voice, HttpError, type AskLog } from "./voice.js";

const askShape = z.object({ text: z.string().min(1).max(2000), conversation: z.string().optional(), source: z.enum(["wake", "direct"]).default("direct") }).strict();
const forgetShape = z.object({ conversation: z.string() }).strict();

async function body(req: IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  let size = 0;
  if (Number(req.headers["content-length"]) > 16_384) throw new HttpError(413, "The request is too large.");
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    size += chunk.length;
    if (size > 16_384) throw new HttpError(413, "The request is too large.");
    chunks.push(chunk);
  }
  try { return JSON.parse(Buffer.concat(chunks).toString("utf8")); }
  catch { throw new HttpError(400, "Invalid JSON."); }
}

function send(res: ServerResponse, status: number, value: object): void {
  res.writeHead(status, { "Content-Type": "application/json" }).end(JSON.stringify(value));
}

export function createVoiceServer(voice: Voice, devices: Device[], allowedHosts: string[] = [],
  now: () => number = Date.now, logger: (log: AskLog) => void = log => console.log(JSON.stringify(log))) {
  const rates = new Map<string, number[]>();
  const hosts = new Set(["localhost", "127.0.0.1", ...allowedHosts].map(host => host.toLowerCase()));
  const server = createServer({ headersTimeout: 10_000, requestTimeout: 30_000 }, async (req, res) => {
    const start = now();
    const path = req.url?.split("?")[0];
    const log: AskLog = { time: new Date(start).toISOString(), device: "unknown", tools: [], modelCalls: 0, tokens: 0, estimatedCost: 0, duration: 0, outcome: "error" };
    try {
      const host = req.headers.host?.replace(/:\d+$/, "").toLowerCase();
      if (!host || !hosts.has(host)) throw new HttpError(403, "Host is not allowed.");
      const device = authenticate(devices, req.headers.authorization);
      if (path !== "/health" && !device) throw new HttpError(401, "A valid device token is required.");
      if (path === "/health") {
        if (req.method !== "GET") throw new HttpError(405, "Method not allowed.");
        send(res, 200, { ok: true });
        return;
      }
      if (path !== "/ask" && path !== "/forget") throw new HttpError(404, "Route not found.");
      if (req.method !== "POST") throw new HttpError(405, "Method not allowed.");
      log.device = device!.name;
      if (path === "/ask") {
        const recent = (rates.get(device!.name) ?? []).filter(time => start - time < 60_000);
        if (recent.length >= 20) throw new HttpError(429, "Too many questions. Try again in a minute.");
        recent.push(start);
        rates.set(device!.name, recent);
        const parsed = askShape.safeParse(await body(req));
        if (!parsed.success) throw new HttpError(400, "Invalid question.");
        const reply = await voice.ask(device!, parsed.data.text, parsed.data.conversation, log, parsed.data.source);
        log.outcome = reply.ignored ? "ignored" : reply.needsYes ? "needs_yes" : "ok";
        send(res, 200, reply);
      } else {
        const parsed = forgetShape.safeParse(await body(req));
        if (!parsed.success) throw new HttpError(400, "Invalid conversation.");
        voice.forget(device!, parsed.data.conversation);
        send(res, 200, { ok: true });
      }
    } catch (error) {
      const status = error instanceof HttpError ? error.status : 500;
      log.outcome = String(status);
      send(res, status, { error: error instanceof HttpError ? error.message : "Vexi could not answer right now." });
      req.resume();
    } finally {
      if (path === "/ask") {
        log.duration = now() - start;
        logger(log);
      }
    }
  });
  server.maxConnections = 50;
  return server;
}

