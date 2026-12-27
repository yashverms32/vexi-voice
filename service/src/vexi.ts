import { Client, StreamableHTTPClientTransport } from "@modelcontextprotocol/client";
import type { Tool, ToolUseBlock, ToolResultBlockParam } from "@anthropic-ai/sdk/resources/messages";
import { z } from "zod";
import type { Scope } from "./auth.js";

const reads = ["services_status", "home_server_status", "search_notes", "read_note", "list_saved_notes"];
const writes = ["save_note", "update_note", "send_instruction"];
export const isWrite = (name: string) => writes.includes(name);
export function permitted(scope: Scope, name: string): boolean {
  return scope === "status" ? ["services_status", "home_server_status"].includes(name) : reads.includes(name) || isWrite(name);
}
export function result(call: ToolUseBlock, content: string, is_error = false): ToolResultBlockParam {
  return { type: "tool_result", tool_use_id: call.id, content, is_error };
}

export function validate(call: ToolUseBlock, tools: Tool[], scope: Scope): boolean {
  const tool = tools.find((tool) => tool.name === call.name);
  if (!tool || !permitted(scope, call.name) || !call.input || typeof call.input !== "object" || Array.isArray(call.input)) return false;
  try {
    return z.fromJSONSchema(tool.input_schema as Parameters<typeof z.fromJSONSchema>[0]).safeParse(call.input).success;
  } catch {
    return false;
  }
}

export class Vexi {
  private client?: Client;
  private loading?: Promise<Tool[]>;
  private cached?: { tools: Tool[]; until: number };
  constructor(private url: URL, private headers: Record<string, string>, private now: () => number) {}

  async tools(): Promise<Tool[]> {
    if (this.cached && this.cached.until > this.now()) return this.cached.tools;
    this.loading ??= this.load().finally(() => { this.loading = undefined; });
    return this.loading;
  }

  private async load(): Promise<Tool[]> {
    try {
      if (!this.client) {
        this.client = new Client({ name: "vexi-voice", version: "1.0.0" });
        await this.client.connect(new StreamableHTTPClientTransport(this.url, { requestInit: { headers: this.headers } }), { timeout: 20_000 });
      }
      // The installed SDK aggregates all pages when no cursor is supplied.
      const { tools } = await this.client.listTools(undefined, { timeout: 20_000 });
      const allowed: Tool[] = tools.filter((tool) => permitted("full", tool.name))
        .map(({ name, description, inputSchema }) => ({ name, description, input_schema: inputSchema }))
        .sort((a, b) => a.name.localeCompare(b.name));
      this.cached = { tools: allowed, until: this.now() + 300_000 };
      return allowed;
    } catch (error) {
      await this.reset();
      throw error;
    }
  }

  private async reset(): Promise<void> {
    const client = this.client;
    this.client = undefined;
    this.cached = undefined;
    await client?.close().catch(() => {});
  }

  async call(call: ToolUseBlock, scope: Scope, tools: Tool[]): Promise<ToolResultBlockParam> {
    if (!validate(call, tools, scope)) return result(call, "Tool or arguments are invalid.", true);
    try {
      if (!this.client) await this.tools();
      const response = await this.client!.callTool({ name: call.name, arguments: call.input as Record<string, unknown> }, { timeout: 20_000 });
      const text = response.content.filter(block => block.type === "text");
      const content = text.length ? text.map(block => block.text).join("\n") : JSON.stringify(response.structuredContent ?? {});
      if (response.isError && isWrite(call.name)) return result(call, "The write failed and may or may not have gone through.", true);
      return result(call, content.length > 20_000 ? content.slice(0, 19_970) + " [Tool result truncated.]" : content, response.isError);
    } catch {
      await this.reset();
      return result(call, isWrite(call.name) ? "The write may or may not have gone through." : "Vexi tools are unavailable right now.", true);
    }
  }
}
