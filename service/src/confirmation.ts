import type { ToolUseBlock } from "@anthropic-ai/sdk/resources/messages";

function spoken(value: unknown): string {
  if (typeof value === "string") return value.replace(/\r\n|[\r\n\u2028\u2029]/g, ", ").replace(/\t/g, " ");
  if (value === null) return "none";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (Array.isArray(value)) return value.map(spoken).join(", ") || "empty list";
  if (typeof value === "object" && value) return Object.entries(value).map(([key, item]) => key + " " + spoken(item)).join(", ") || "empty object";
  return String(value);
}

// "notes/2026-12-24-211429-check-orion-s-backups.md" is slow and unclear aloud.
// The date and time stay, because two notes can share a title.
function spokenPath(path: string): string {
  const match = /^notes\/(\d{4}-\d{2}-\d{2})-(\d{2})(\d{2})\d{2}-([a-z0-9-]+)\.md$/.exec(path);
  if (!match) return "at path " + spoken(path);
  const title = match[4]!.replace(/-s(?=-|$)/g, "'s").replaceAll("-", " ");
  return `called ${title}, saved ${match[1]} at ${match[2]}:${match[3]}`;
}

export function confirmation(call: ToolUseBlock): string {
  const args = call.input as Record<string, unknown>;
  const labels: Record<string, string> = {
    title: "title", text: "saying", kind: "kind", due: "due date", topic: "topic",
    done: "marked done", thread: "to thread",
  };
  const details = Object.entries(args).map(([key, value]) => {
    if (key === "path" && typeof value === "string") return spokenPath(value);
    const label = Object.hasOwn(labels, key) ? labels[key] : key;
    return label + " " + spoken(value);
  }).join(", ");
  const action = call.name === "save_note" ? "Save a note" : call.name === "update_note" ? "Update a note" : "Send an instruction";
  return action + (details.startsWith("called ") ? " " : " with ") + details + ". Say yes to go ahead.";
}
