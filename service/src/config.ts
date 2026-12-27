import { z } from "zod";

function setting<T>(name: string, read: () => T): T {
  try { return read(); }
  catch { throw new Error(name); }
}

export function configuration(env: NodeJS.ProcessEnv) {
  const key = setting("ANTHROPIC_API_KEY", () => z.string().trim().min(1).parse(env.ANTHROPIC_API_KEY));
  const headers = setting("VEXI_HEADERS", () => {
    const headers = z.record(z.string(), z.string()).parse(JSON.parse(env.VEXI_HEADERS ?? "{}"));
    new Headers(headers);
    return headers;
  });
  // The key that signs this service in to the full Vexi server.
  if (env.VEXI_KEY) {
    headers.Authorization = setting("VEXI_KEY", () => "Bearer " + z.string().regex(/^[\x21-\x7e]{32,256}$/).parse(env.VEXI_KEY));
  }
  const url = setting("VEXI_URL", () => {
    const url = new URL(env.VEXI_URL ?? "http://vexi-public:3000/mcp");
    if (!["http:", "https:"].includes(url.protocol)) throw new Error();
    return url;
  });
  // Names and facts about the owner that Claude needs, kept out of the code.
  const about = setting("OWNER_CONTEXT", () => z.string().trim().max(4000).parse(env.OWNER_CONTEXT ?? ""));
  const limit = (name: string, fallback: number) => setting(name, () => {
    const value = env[name];
    if (value !== undefined && !value.trim()) throw new Error();
    return z.number().finite().nonnegative().parse(Number(value ?? fallback));
  });
  const zone = setting("TIME_ZONE", () => {
    const value = env.TIME_ZONE ?? "America/New_York";
    new Intl.DateTimeFormat("en-US", { timeZone: value });
    return value;
  });
  return {
    key, headers, url, zone, about,
    model: env.MODEL ?? "claude-haiku-5-5",
    daily: limit("DAILY_LIMIT_USD", 0.50),
    monthly: limit("MONTHLY_LIMIT_USD", 5),
  };
}
