import { randomBytes } from "node:crypto";
import { digest } from "./auth.js";
const [name, scope] = process.argv.slice(2);
if (!name || !/^[a-zA-Z0-9_-]+$/.test(name) || (scope !== "full" && scope !== "status")) {
  console.error("Usage: npm run new-device -- laptop full");
  process.exit(1);
}
const token = randomBytes(32).toString("base64url");
console.log("Device token: " + token);
console.log("DEVICES entry: " + name + ":" + scope + ":" + digest(token).toString("hex"));
