import { readFile, writeFile } from "node:fs/promises"
import Ajv from "ajv"
import standalone from "ajv/dist/standalone/index.js"
import { compile } from "json-schema-to-typescript"

// Precompile validators so the web app can run without dynamic code execution.
const schema = JSON.parse(await readFile("src/contract.json", "utf8"))
const ajv = new Ajv({ code: { source: true }, inlineRefs: false, strict: true })
ajv.addSchema(schema, "contract")
const refs = {}
const exports = []
const models = Object.values(schema.properties).map((model) => model.$ref.split("/").at(-1))
for (const name of ["Id", ...models]) {
  refs[`is${name}`] = `contract#/$defs/${name}`
  exports.push(`export function is${name}(value: unknown): value is import("./contract").${name}`)
}
await writeFile("src/validate.cjs", standalone(ajv, refs))
await writeFile("src/validate.d.cts", exports.join("\n"))
await writeFile("src/contract.d.ts", await compile(schema, "Api", { format: false, bannerComment: "" }))
