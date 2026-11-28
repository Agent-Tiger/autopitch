import "server-only";
import { createCipheriv, randomBytes } from "node:crypto";

/** AES-256-GCM. Output: base64(iv[12] || tag[16] || ciphertext). The worker decrypts with the same key. */
export function encryptSecret(plain: string): string {
  const b64 = process.env.RUN_SECRET_KEY;
  if (!b64) throw new Error("RUN_SECRET_KEY is not set");
  const key = Buffer.from(b64, "base64");
  if (key.length !== 32) throw new Error("RUN_SECRET_KEY must be 32 bytes, base64");
  const iv = randomBytes(12);
  const c = createCipheriv("aes-256-gcm", key, iv);
  const ct = Buffer.concat([c.update(plain, "utf8"), c.final()]);
  return Buffer.concat([iv, c.getAuthTag(), ct]).toString("base64");
}
