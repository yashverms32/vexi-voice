import { createHash, timingSafeEqual } from "node:crypto";

export type Scope = "full" | "status";
export interface Device {
  name: string;
  scope: Scope;
  hash: Buffer;
}

export function digest(token: string): Buffer {
  return createHash("sha256").update(token).digest();
}

export function parseDevices(value: string): Device[] {
  const names = new Set<string>();
  const hashes = new Set<string>();
  return value.split(",").map((entry) => {
    const [name, scope, hash, extra] = entry.trim().split(":");
    if (!name || !/^[a-zA-Z0-9_-]+$/.test(name) || names.has(name) ||
        (scope !== "full" && scope !== "status") || !hash || !/^[a-fA-F0-9]{64}$/.test(hash) || extra !== undefined || hashes.has(hash.toLowerCase())) {
      throw new Error("DEVICES is missing or malformed.");
    }
    names.add(name);
    hashes.add(hash.toLowerCase());
    return { name, scope, hash: Buffer.from(hash, "hex") };
  });
}

export function authenticate(devices: Device[], header: string | undefined): Device | undefined {
  const token = /^Bearer (\S+)$/i.exec(header ?? "")?.[1];
  if (!token) return undefined;
  const hash = digest(token);
  let found: Device | undefined;
  for (const device of devices) {
    if (timingSafeEqual(hash, device.hash)) found = device;
  }
  return found;
}

