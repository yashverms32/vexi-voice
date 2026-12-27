import { createInterface } from "node:readline/promises";
import { stdin, stdout } from "node:process";

const url = process.env.VOICE_URL;
const token = process.env.VOICE_TOKEN;
if (!url || !token) {
  console.error("Set VOICE_URL and VOICE_TOKEN.");
  process.exit(1);
}
let conversation: string | undefined;
const args = process.argv.slice(2);
const source = args.includes("--wake") ? "wake" : "direct";
async function ask(text: string) {
  const response = await fetch(new URL("/ask", url), {
    method: "POST", headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: JSON.stringify({ text, conversation, source }),
  });
  const data = await response.json();
  if (response.ok) { conversation = data.conversation ?? undefined; console.log(data.ignored ? "(Vexi stayed quiet)" : data.reply); }
  else console.error(data.error);
}
const lines = createInterface({ input: stdin, output: stdout });
const input = lines[Symbol.asyncIterator]();
try {
  const initial = args.filter(arg => arg !== "--wake").join(" ");
  if (initial) await ask(initial);
  for await (const line of input) {
    if (line.trim()) await ask(line);
  }
} catch { console.error("Could not reach Vexi."); }
finally { lines.close(); }
