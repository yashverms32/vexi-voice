import { mkdirSync, readFileSync, writeFileSync, renameSync } from "node:fs";
import { join } from "node:path";
import { z } from "zod";
import type { Usage } from "@anthropic-ai/sdk/resources/messages";

const prices = { "claude-haiku-5-5": { input: 0.10, output: 0.50 } };
const totalsShape = z.object({ days: z.record(z.string().regex(/^\d{4}-\d{2}-\d{2}$/), z.number().finite().nonnegative()) }).strict();

export function inputTokens(usage: Usage): number {
  return usage.input_tokens + (usage.cache_creation_input_tokens ?? 0) + (usage.cache_read_input_tokens ?? 0);
}

export class Spending {
  private totals: z.infer<typeof totalsShape> = { days: {} };
  private file: string;
  private price: (typeof prices)[keyof typeof prices];
  private failed = false;
  constructor(dir: string, model: string, private daily: number, private monthly: number) {
    if (!Object.hasOwn(prices, model)) throw new Error("MODEL has no configured price.");
    this.price = prices[model as keyof typeof prices];
    if (![daily, monthly].every((n) => Number.isFinite(n) && n >= 0)) throw new Error("Invalid spending limit.");
    try { mkdirSync(dir, { recursive: true }); }
    catch { throw new Error("Cannot read usage totals."); }
    this.file = join(dir, "usage.json");
    try {
      this.totals = totalsShape.parse(JSON.parse(readFileSync(this.file, "utf8")));
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw new Error("Cannot read usage totals.");
    }
  }

  allowed(now: number): boolean {
    const day = new Date(now).toISOString().slice(0, 10);
    const month = day.slice(0, 7);
    const sum = Object.entries(this.totals.days).filter(([date]) => date.startsWith(month))
      .reduce((total, [, cost]) => total + cost, 0);
    return !this.failed && (this.totals.days[day] ?? 0) < this.daily && sum < this.monthly;
  }

  record(now: number, usage: Usage): number {
    const cost = (this.price.input * (usage.input_tokens + 1.25 * (usage.cache_creation_input_tokens ?? 0)
      + 0.1 * (usage.cache_read_input_tokens ?? 0)) + this.price.output * usage.output_tokens) / 1_000_000;
    const day = new Date(now).toISOString().slice(0, 10);
    this.totals.days[day] = (this.totals.days[day] ?? 0) + cost;
    try {
      writeFileSync(this.file + ".tmp", JSON.stringify(this.totals), { mode: 0o600 });
      renameSync(this.file + ".tmp", this.file);
    } catch {
      this.failed = true;
      throw new Error("Cannot save usage totals.");
    }
    return cost;
  }
}

