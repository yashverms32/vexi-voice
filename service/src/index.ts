import Anthropic from "@anthropic-ai/sdk";
import { parseDevices } from "./auth.js";
import { configuration } from "./config.js";
import { Spending } from "./spending.js";
import { Vexi } from "./vexi.js";
import { Voice } from "./voice.js";
import { createVoiceServer } from "./server.js";

// Only these fixed setting names can appear in startup diagnostics.
let setting = "DEVICES";
try {
  const env = process.env;
  const devices = parseDevices(env.DEVICES ?? "");
  setting = "configuration";
  const config = configuration(env);
  setting = "MODEL or usage file (DATA_DIR)";
  const spending = new Spending(env.DATA_DIR || "data", config.model, config.daily, config.monthly);
  setting = "VEXI_URL or VEXI_HEADERS";
  const vexi = new Vexi(config.url, config.headers, Date.now);
  setting = "ANTHROPIC_API_KEY";
  const claude = new Anthropic({ apiKey: config.key, timeout: 30_000, maxRetries: 1 });
  const voice = new Voice(params => claude.messages.create(params), vexi, spending, config.model, config.zone, Date.now, config.about);
  setting = "HOST or PORT";
  const server = createVoiceServer(voice, devices, (env.ALLOWED_HOSTS ?? "").split(",").map(s => s.trim()).filter(Boolean));
  server.on("error", () => { console.error("Vexi could not start. Check HOST or PORT."); process.exitCode = 1; });
  server.listen(Number(env.PORT || 3100), env.HOST || "127.0.0.1");
  process.on("SIGTERM", () => { server.close(); server.closeIdleConnections(); });
} catch (error) {
  const message = error instanceof Error ? error.message : "";
  const names = ["ANTHROPIC_API_KEY", "VEXI_HEADERS", "VEXI_KEY", "VEXI_URL", "DAILY_LIMIT_USD", "MONTHLY_LIMIT_USD", "TIME_ZONE", "OWNER_CONTEXT"];
  if (names.includes(message)) setting = message;
  if (message === "MODEL has no configured price.") setting = "MODEL";
  if (message === "Cannot read usage totals.") setting = "usage file (DATA_DIR)";
  console.error("Vexi could not start. Check " + setting + ".");
  process.exitCode = 1;
}
