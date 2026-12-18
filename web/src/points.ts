import type { Element, ElementContent, Root, Text } from "hast"

// The synthesis prompt in server/desk/discussion.py defines this section.
// Only the host chooses what matters. The Web merely checks each citation
// against the public record and never guesses from wording.
export type Status = "verified" | "unverified" | "refuted" | "disputed"
export const statusLabels: Record<Status, string> = {
  verified: "已核实",
  unverified: "未核实",
  refuted: "被推翻",
  disputed: "有分歧",
}
const statuses = new Map(Object.entries(statusLabels).map(([status, label]) => [label, status as Status]))

export type Citation = { agent: string; quote: string }
export type Point = { status: Status; claim: string; citations: Citation[] }

const MAX_POINTS = 5
const heading = /^\s*(?:#{1,6}\s*)?(?:\*\*)?结论要点(?:\*\*)?\s*[:：]?\s*$/
const item = /^\s*[-*]\s*【(已核实|未核实|被推翻|有分歧)】\s*(.+?)\s*——\s*(.+?)\s*$/
const citation = /([A-Za-z][\w.-]{0,63})\s*[:：]\s*「([^「」]{2,240})」/g

/** Return null when the synthesis has no such section, e.g. older answers. */
export function parsePoints(text: string): Point[] | null {
  const lines = text.split("\n")
  const start = lines.findLastIndex((line) => heading.test(line))
  if (start < 0) return null
  const points: Point[] = []
  for (const line of lines.slice(start + 1)) {
    if (!line.trim()) continue
    const match = item.exec(line)
    if (!match) break
    const [, label, claim, sources] = match
    const status = label && statuses.get(label)
    if (!status || !claim || !sources) break
    const citations = Array.from(sources.matchAll(citation), ([, agent, quote]) => ({
      agent: (agent ?? "").toLowerCase(),
      quote: (quote ?? "").trim(),
    }))
    points.push({ status, claim, citations })
    if (points.length === MAX_POINTS) break
  }
  return points
}

// Markdown markers and line wrapping differ between the raw reply the host
// read and the rendered page. Compare the remaining characters only.
const ignored = /[\s*_`]/g

export function plain(text: string) {
  return text.replace(ignored, "")
}

export type Anchor = { key: string; quote: string }
type Run = { start: number; node: Text; parent: Element }
type Block = { text: string; runs: Run[] }

function blocks(root: Root) {
  const result: Block[] = []
  function walk(node: Element, block?: Block) {
    if (["script", "style"].includes(node.tagName)) return
    let current = block
    if (/^(?:p|li|td|th|pre|h[1-6])$/.test(node.tagName)) {
      current = { text: "", runs: [] }
      result.push(current)
    }
    for (const child of node.children) {
      if (child.type === "element") walk(child, current)
      else if (current && child.type === "text") {
        current.runs.push({ start: current.text.length, node: child, parent: node })
        current.text += child.value
      }
    }
  }
  for (const child of root.children) if (child.type === "element") walk(child)
  return result
}

function find(block: Block, quote: string) {
  const offsets: number[] = []
  let compact = ""
  for (let index = 0; index < block.text.length; index++) {
    const char = block.text.charAt(index)
    if (plain(char)) {
      compact += char
      offsets.push(index)
    }
  }
  const at = compact.indexOf(quote)
  const start = offsets[at]
  const last = offsets[at + quote.length - 1]
  return at < 0 || start === undefined || last === undefined ? null : { start, end: last + 1 }
}

function wrap(block: Block, key: string, start: number, end: number) {
  for (const { start: offset, node, parent } of block.runs) {
    const from = Math.max(0, start - offset)
    const to = Math.min(node.value.length, end - offset)
    if (from >= to) continue
    const parts: ElementContent[] = []
    if (from) parts.push({ type: "text", value: node.value.slice(0, from) })
    parts.push({
      type: "element",
      tagName: "mark",
      properties: { dataQuote: key },
      children: [{ type: "text", value: node.value.slice(from, to) }],
    })
    if (to < node.value.length) parts.push({ type: "text", value: node.value.slice(to) })
    parent.children.splice(parent.children.indexOf(node), 1, ...parts)
  }
}

/** Mark each cited sentence where it actually appears. Text nodes change after a wrap, so index again. */
export function markQuotes({ anchors }: { anchors: Anchor[] }) {
  return (tree: Root) => {
    for (const { key, quote } of anchors) {
      const target = plain(quote)
      if (!target) continue
      for (const block of blocks(tree)) {
        const range = find(block, target)
        if (range) {
          wrap(block, key, range.start, range.end)
          break
        }
      }
    }
  }
}
