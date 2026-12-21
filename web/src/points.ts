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
export function parsePoints(text: string): { body: string; points: Point[] } | null {
  const lines = text.split("\n")
  const start = lines.findLastIndex((line) => heading.test(line))
  if (start < 0) return null
  const points: Point[] = []
  let end = start + 1
  for (; end < lines.length && points.length < MAX_POINTS; end++) {
    const line = lines[end] ?? ""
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
    if (!citations.length || citations.some((c) => !c.quote)) break
    points.push({ status, claim, citations })
  }
  if (!points.length) return { body: text, points }
  const body = [lines.slice(0, start), lines.slice(end)]
    .map((section) => section.join("\n").trim())
    .filter(Boolean)
    .join("\n\n")
  return { body, points }
}

// Markdown markers and line wrapping differ between the raw reply the host
// read and the rendered page. Compare the remaining characters only.
const ignored = /[\s*_`]/g

export function plain(text: string) {
  return text.replace(ignored, "")
}

export type Anchor = { key: string; quote: string; focused?: boolean }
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

type Hit = Anchor & { start: number; end: number }

// Split each original text node only once. A clicked citation takes precedence
// over passive highlights, even when two summaries quote overlapping text.
function wrap(block: Block, hits: Hit[]) {
  for (const { start: offset, node, parent } of block.runs) {
    const end = offset + node.value.length
    const matches = hits.filter((h) => h.start < end && h.end > offset)
    if (!matches.length) continue
    const edges = new Set([offset, end])
    for (const h of matches) {
      edges.add(Math.max(offset, h.start))
      edges.add(Math.min(end, h.end))
    }
    const parts: ElementContent[] = []
    let start = offset
    for (const stop of [...edges].sort((a, b) => a - b)) {
      if (start === stop) continue
      const hit = matches.find((h) => h.start <= start && start < h.end)
      const value = node.value.slice(start - offset, stop - offset)
      const prior = parts.at(-1)
      if (!hit) parts.push({ type: "text", value })
      else if (prior?.type === "element" && prior.properties.dataQuote === hit.key) {
        prior.children.push({ type: "text", value })
      } else {
        parts.push({
          type: "element",
          tagName: "mark",
          properties: hit.focused ? { dataQuote: hit.key, dataFocused: "true" } : { dataQuote: hit.key },
          children: [{ type: "text", value }],
        })
      }
      start = stop
    }
    parent.children.splice(parent.children.indexOf(node), 1, ...parts)
  }
}

export function markQuotes({ anchors }: { anchors: Anchor[] }) {
  return (tree: Root) => {
    const content = blocks(tree)
    const hits = new Map<Block, Hit[]>()
    const seen = new Set<string>()
    for (const anchor of anchors) {
      const target = plain(anchor.quote)
      if (!target || seen.has(target)) continue
      seen.add(target)
      for (const block of content) {
        const range = find(block, target)
        if (!range) continue
        const list = hits.get(block) ?? []
        list.push({ ...anchor, ...range })
        hits.set(block, list)
        break
      }
    }
    for (const [block, ranges] of hits) wrap(block, ranges)
  }
}
