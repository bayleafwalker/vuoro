// Prints the TypeScript verdict for every shared vector as JSON.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { classifyError } from "../typescript/errors.ts";
import { canonicalJson, semanticSha256, verifyBinding } from "../typescript/semantics.ts";

const [modules, corpusSchema] = process.argv.slice(2) as [string, string];
const Ajv = createRequire(`${modules}/`)("ajv/dist/2020.js").default;
const read = (path: string) => JSON.parse(readFileSync(path, "utf8"));
const vectors = (name: string) => read(new URL(`../vectors/${name}.json`, import.meta.url).pathname);
const formats = new URL("../src/vuoro_contracts/formats/", import.meta.url).pathname;

function validators(bundle: { $defs: Record<string, { $id: string }> }) {
  const ajv = new Ajv({ strict: false });
  for (const schema of Object.values(bundle.$defs)) ajv.addSchema(schema);
  return (type: string, value: unknown): boolean => ajv.getSchema(`${type}.json`)(value);
}

const accepted = (action: () => unknown): boolean => { try { action(); return true; } catch { return false; } };
const acceptedLater = async (action: () => Promise<unknown>) => { try { await action(); return true; } catch { return false; } };

const domain = validators(read(`${formats}domain.schema.json`));
const corpus = validators(read(corpusSchema));
const table = read(`${formats}error-codes.json`);
const semantics = vectors("semantics");
const typing = vectors("typing");
const encode = (text: string) => new TextEncoder().encode(text);
const decode = (text: string) => new Uint8Array(Buffer.from(text, "base64"));
const withDefault: Record<string, unknown> = {};

const out = {
  values: vectors("domain-values").map((v: any) => domain(v.type, v.value)),
  errors: vectors("errors").map((v: any) => classifyError(table, v.code, v.http_status,
    { readOnly: v.read_only, idempotencyKey: v.idempotency_key, sent: v.sent })),
  typing: typing.cases.map((v: any) => {
    const value = { ...typing.base, ...v.set };
    for (const name of v.unset ?? []) delete value[name];
    return corpus("Record1", value);
  }),
  bytes: typing.cases.filter((v: any) => v.bytes_hex).map((v: any) => Buffer.from(decode(v.set.body)).toString("hex")),
  defaultFilledIn: corpus("WithDefault", withDefault) && "limit" in withDefault,
  canonical: semantics.valid.map((v: any) => canonicalJson(encode(v.original))),
  digests: await Promise.all(semantics.valid.map((v: any) => semanticSha256(v.domain, encode(v.original)))),
  invalid: semantics.invalid.map((v: any) => accepted(() => canonicalJson(decode(v.original_base64)))),
  invalidDomains: await Promise.all(semantics.invalid_domains.map((d: string) => acceptedLater(() => semanticSha256(d, encode("{}"))))),
  bindings: await Promise.all((read("/dev/stdin") as any[]).map((b) => acceptedLater(() => verifyBinding(b, "example.item/v1")))),
};
process.stdout.write(JSON.stringify(out));
