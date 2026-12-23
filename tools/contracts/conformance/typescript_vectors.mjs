// Runs inside an offline npm consumer. Reads cases, never opens a connection.
import {readFileSync} from "node:fs";
const [name, casesPath] = process.argv.slice(2);
const {createValidatedClient, strictDecode, ABSENT} = await import(name);
const report = [];
for (const item of JSON.parse(readFileSync(casesPath, "utf8"))) {
  const sent = [];
  const client = createValidatedClient({
    baseUrl: "https://conformance.invalid",
    fetch: async (request) => {
      sent.push(await request.text());
      return new Response(item.response, {status: item.status, headers: {"content-type": "application/json"}});
    },
  });
  const row = {name: item.name, sent};
  try {
    const body = strictDecode(new TextEncoder().encode(item.request), 4096);
    const result = await client[item.operation]({body});
    row.status = result.status;
    row.body = result.body === ABSENT ? "(absent)" : result.body;
    row.valid = true;
  } catch (error) {
    if (typeof error.code !== "string") throw error;
    row.valid = false;
    row.code = error.code;
  }
  report.push(row);
}
process.stdout.write(JSON.stringify(report));
