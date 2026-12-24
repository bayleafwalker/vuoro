// Same rules as vuoro_contracts.semantics. No dependencies; copy or import this file.
// Works on the received bytes, because JSON.parse hides 1.0, 1e2 and duplicate names.

const MAX_BYTES = 4 * 1024 * 1024;
const MAX_NODES = 100_000;
const DOMAIN = /^(?=[\s\S]{1,128}$)[a-z][a-z0-9.-]*(?:\/[a-z0-9.-]+)*\/v[1-9][0-9]*$/;

export class SemanticsError extends Error {}

function fail(): never {
  throw new SemanticsError("json");
}

/** RFC 8785 text of a JSON document restricted to safe integers. */
export function canonicalJson(original: Uint8Array): string {
  if (original.byteLength > MAX_BYTES) fail();
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(original);
  } catch {
    fail();
  }
  let at = 0;
  let nodes = 0;
  const space = () => { while (at < text.length && " \t\r\n".includes(text[at]!)) at++; };
  const take = (pattern: RegExp): string => {
    pattern.lastIndex = at;
    const match = pattern.exec(text);
    if (!match) fail();
    at = pattern.lastIndex;
    return match[0];
  };
  const string = (): string => {
    const value = JSON.parse(take(/"(?:[^"\\\u0000-\u001f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"/y)) as string;
    if (/[\ud800-\udfff]/u.test(value)) fail();
    return value;
  };
  const value = (depth: number): string => {
    if (depth > 64 || ++nodes > MAX_NODES) fail();
    space();
    const next = text[at];
    if (next === '"') return JSON.stringify(string());
    if (next === "[" || next === "{") {
      const close = next === "[" ? "]" : "}";
      const items: string[] = [];
      const members = new Map<string, string>();
      at++;
      space();
      if (text[at] === close) at++;
      else for (;;) {
        if (next === "[") items.push(value(depth + 1));
        else {
          space();
          const name = string();
          space();
          if (text[at++] !== ":" || members.has(name)) fail();
          members.set(name, value(depth + 1));
        }
        space();
        const separator = text[at++];
        if (separator === close) break;
        if (separator !== ",") fail();
      }
      if (next === "[") return `[${items.join(",")}]`;
      // The default sort compares UTF-16 code units, as RFC 8785 requires.
      return `{${[...members.keys()].sort().map((name) => `${JSON.stringify(name)}:${members.get(name)}`).join(",")}}`;
    }
    const token = take(/true|false|null|-?(?:0|[1-9][0-9]*)(?![0-9.eE])/y);
    if (/^[tfn]/.test(token)) return token;
    if (!Number.isSafeInteger(Number(token))) fail();
    return String(Number(token));
  };
  const result = value(0);
  space();
  if (at !== text.length) fail();
  return result;
}

async function sha256(...parts: Uint8Array[]): Promise<string> {
  const joined = new Uint8Array(parts.reduce((size, part) => size + part.length, 0));
  let offset = 0;
  for (const part of parts) { joined.set(part, offset); offset += part.length; }
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", joined));
  return Array.from(digest, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export async function semanticSha256(domain: string, original: Uint8Array): Promise<string> {
  if (!DOMAIN.test(domain)) throw new SemanticsError("domain");
  const encoder = new TextEncoder();
  return sha256(encoder.encode(`${domain}\u0000`), encoder.encode(canonicalJson(original)));
}

export interface SemanticBinding {
  schema: "vuoro-semantic-binding/v1";
  domain: string;
  semantic_sha256: string;
  original_sha256: string;
  original: string;
}

const MEMBERS = ["domain", "original", "original_sha256", "schema", "semantic_sha256"];

/** Return the original bytes, or refuse. `domain` is the one the caller expects. */
export async function verifyBinding(binding: SemanticBinding, domain: string): Promise<Uint8Array> {
  let original: Uint8Array;
  try {
    if (Object.keys(binding).sort().join() !== MEMBERS.join()) throw new Error();
    const raw = atob(binding.original);
    if (btoa(raw) !== binding.original) throw new Error();
    original = Uint8Array.from(raw, (character) => character.charCodeAt(0));
  } catch {
    throw new SemanticsError("binding");
  }
  if (binding.schema !== "vuoro-semantic-binding/v1" || binding.domain !== domain
      || binding.original_sha256 !== await sha256(original)
      || binding.semantic_sha256 !== await semanticSha256(domain, original)) {
    throw new SemanticsError("binding");
  }
  return original;
}
