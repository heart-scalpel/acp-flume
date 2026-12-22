import type { Element, ElementContent, Root, Text } from "hast"

// The synthesis prompt in server/desk/discussion.py defines this section.
// Only the host chooses what matters. The Web merely checks each citation
// against the public record and never guesses from wording.
export type Status = "conclusion" | "proposal" | "unverified" | "refuted" | "disputed"
export const statusLabels: Record<Status, string> = {
  conclusion: "结论",
  proposal: "建议",
  unverified: "未核实",
  refuted: "被推翻",
  disputed: "有分歧",
}
const statuses = new Map(Object.entries(statusLabels).map(([status, label]) => [label, status as Status]))
// A legacy host's assertion of verification isn't a check performed by the desk.
statuses.set("已核实", "conclusion")

export type Reason = { label: string; text: string }
export type Citation = { agent: string; quote: string; position?: number; reason?: Reason }
export type Point = { status: Status; claim: string; citations: Citation[] }

const MAX_POINTS = 5
const heading = /^\s*(?:#{1,6}\s*)?(?:\*\*)?结论要点(?:\*\*)?\s*[:：]?\s*$/
const item = /^\s*[-*]\s*(?:\*\*)?【([^】]+)】(?:\*\*)?\s*(.+?)\s*$/
const detail = /^\s*[-*]?\s*(?:\*\*)?(依据|分歧|改判)(?:\*\*)?\s*[:：]\s*(.+)$/
const sourced = /^(.+?)\s*(?:——|—|--)\s*([A-Za-z][\w.-]{0,63}(?:#\d+)?\s*[:：]\s*「.+)$/
// A quote ends at the 」 that closes the line or precedes the next source,
// so the reviewer's own 「」 inside a quote stay part of it.
const citation =
  /([A-Za-z][\w.-]{0,63})(?:#([1-9]\d{0,5}))?\s*[:：]\s*「(.{2,400}?)」(?=\s*(?:[；;，,、]?\s*[A-Za-z][\w.-]{0,63}(?:#\d+)?\s*[:：]\s*「|[。.]?\s*$))/gu

function sources(line: string, label?: string) {
  const [, text, quotes] = sourced.exec(line) ?? []
  if (!text || !quotes) return
  const reason = label ? { label, text } : undefined
  const citations: Citation[] = []
  let end = 0
  for (const match of quotes.matchAll(citation)) {
    const [, agent, position, quote] = match
    if (!agent || !quote?.trim() || !/^\s*[；;，,、]?\s*$/.test(quotes.slice(end, match.index))) return
    citations.push({
      agent: agent.toLowerCase(),
      quote: quote.trim(),
      ...(position && { position: Number(position) }),
      ...(reason && { reason }),
    })
    end = match.index + match[0].length
  }
  if (citations.length && /^\s*[。.]?\s*$/.test(quotes.slice(end))) return { text, citations }
}

/** Return null when the synthesis has no such section, e.g. older answers. */
export function parsePoints(text: string): { body: string; points: Point[] } | null {
  const lines = text.split("\n")
  const start = lines.findLastIndex((line) => heading.test(line))
  if (start < 0) return null
  const points: Point[] = []
  let end = start + 1
  while (end < lines.length && points.length < MAX_POINTS) {
    const line = lines[end] ?? ""
    if (!line.trim()) {
      end++
      continue
    }
    const [, label, claim] = item.exec(line) ?? []
    const status = label && statuses.get(label)
    if (!status || !claim) break
    // Older summaries put all quotes on the claim itself. Keep a malformed
    // block in the original body instead of attaching it to another claim.
    const inline = sources(claim)
    const citations = inline?.citations ?? []
    let next = end + 1
    while (next < lines.length) {
      const row = lines[next] ?? ""
      if (!row.trim()) {
        next++
        continue
      }
      const [, kind, value] = detail.exec(row) ?? []
      if (!kind || !value || citations.some((c) => c.reason?.label === kind)) break
      const step = sources(value, kind)
      if (!step) break
      citations.push(...step.citations)
      next++
    }
    if (!citations.length) break
    points.push({ status, claim: inline?.text ?? claim, citations })
    end = next
  }
  if (!points.length) return { body: text, points }
  const body = [lines.slice(0, start), lines.slice(end)]
    .map((section) => section.join("\n").trim())
    .filter(Boolean)
    .join("\n\n")
  return { body, points }
}

// The host copies from the raw Markdown it read, while the reader sees the
// rendered page. Both sides are folded the same way: whitespace and inline
// Markdown markers are dropped, full-width forms and quotation marks are
// unified. Nothing else is forgiven, so a changed word still fails to match.
const dropped = /[\s*_`~|]/u
const doubleQuotes = /[“”„‟«»「」『』〝〞"]/gu
const singleQuotes = /[‘’‚‛']/gu
const edges = /^["'。，、；：！？…,.;:!?]+|["'。，、；：！？…,.;:!?]+$/gu

function fold(char: string) {
  if (dropped.test(char)) return ""
  return char
    .normalize("NFKC")
    .toLowerCase()
    .replace(doubleQuotes, '"')
    .replace(singleQuotes, "'")
    .replace(/[\s*_`~|]/gu, "")
}

function folded(text: string) {
  return Array.from(text, fold).join("")
}

/** Quotes are often copied with inline Markdown. Show the words a reader saw. */
export function readable(quote: string) {
  return quote
    .replace(/!?\[([^\]\n]*)\]\([^)\n]*\)/g, "$1")
    .replace(/\*\*|__|`/g, "")
    .trim()
}

/** The comparable form of a quote. Surrounding punctuation is not evidence. */
export function needle(quote: string) {
  const value = folded(quote).replace(edges, "")
  return value.length >= 2 ? value : ""
}

/** The comparable form of a raw Markdown reply, as the reader would see it. */
export function haystack(markdown: string) {
  const visible = markdown
    .replace(/!?\[([^\]\n]*)\]\([^)\n]*\)/g, "$1")
    .replace(/^[ \t]{0,3}(?:>[ \t]?)*(?:#{1,6}[ \t]+|[-*+][ \t]+|\d{1,9}[.)][ \t]+)?/gm, "")
    .replace(/\\([\\`*_{}[\]()#+\-.!|~>])/g, "$1")
  return folded(visible)
}

export type Anchor = { key: string; quote: string; focused?: boolean }
type Run = { start: number; node: Text; parent: Element }
type Page = { text: string; runs: Run[] }

// The whole rendered answer is one searchable text, matching the raw reply
// the citation was verified against, even when a quote spans paragraphs.
function page(root: Root) {
  const result: Page = { text: "", runs: [] }
  function walk(node: Root | Element) {
    if (node.type === "element" && ["script", "style"].includes(node.tagName)) return
    for (const child of node.children) {
      if (child.type === "element") walk(child)
      else if (child.type === "text" && node.type === "element") {
        result.runs.push({ start: result.text.length, node: child, parent: node })
        result.text += child.value
      }
    }
  }
  walk(root)
  return result
}

type Index = { text: string; starts: number[]; ends: number[] }

function index(text: string): Index {
  const result: Index = { text: "", starts: [], ends: [] }
  let offset = 0
  for (const char of text) {
    const value = fold(char)
    for (let i = 0; i < value.length; i++) {
      result.starts.push(offset)
      result.ends.push(offset + char.length)
    }
    result.text += value
    offset += char.length
  }
  return result
}

function locate(at: Index, target: string) {
  const found = at.text.indexOf(target)
  const start = at.starts[found]
  const end = at.ends[found + target.length - 1]
  return found < 0 || start === undefined || end === undefined ? null : { start, end }
}

type Hit = { keys: string[]; focused: boolean; start: number; end: number }

// Split each original text node only once. A clicked citation takes precedence
// over passive highlights, even when two summaries quote overlapping text.
// Every quote is one keyboard stop, however many nodes it spans.
function wrap(text: Page, hits: Hit[]) {
  const reachable = new Set<Hit>()
  for (const { start: offset, node, parent } of text.runs) {
    const end = offset + node.value.length
    const matches = hits.filter((h) => h.start < end && h.end > offset)
    // Whitespace between blocks, e.g. inside a list, cannot hold a mark.
    if (!matches.length || !node.value.trim()) continue
    const cuts = new Set([offset, end])
    for (const h of matches) {
      cuts.add(Math.max(offset, h.start))
      cuts.add(Math.min(end, h.end))
    }
    const parts: ElementContent[] = []
    let start = offset
    for (const stop of [...cuts].sort((a, b) => a - b)) {
      if (start === stop) continue
      // Overlapping quotes share the overlap, so it leads to every conclusion.
      const covering = matches
        .filter((h) => h.start <= start && start < h.end)
        .sort((a, b) => Number(b.focused) - Number(a.focused))
      const hit = covering[0]
      const value = node.value.slice(start - offset, stop - offset)
      const prior = parts.at(-1)
      const keys = [...new Set(covering.flatMap((h) => h.keys))].join(" ")
      if (!hit) parts.push({ type: "text", value })
      else if (prior?.type === "element" && prior.properties.dataQuote === keys) {
        prior.children.push({ type: "text", value })
      } else {
        parts.push({
          type: "element",
          tagName: "mark",
          properties: {
            dataQuote: keys,
            ...(hit.focused ? { dataFocused: "true" } : {}),
            tabIndex: covering.every((h) => reachable.has(h)) ? -1 : 0,
            role: "button",
            ariaHaspopup: "dialog",
          },
          children: [{ type: "text", value }],
        })
        for (const h of covering) reachable.add(h)
      }
      start = stop
    }
    parent.children.splice(parent.children.indexOf(node), 1, ...parts)
  }
}

/** Mark each quote once. Citations of the same words share one mark. */
export function markQuotes({ anchors }: { anchors: Anchor[] }) {
  return (tree: Root) => {
    const text = page(tree)
    const at = index(text.text)
    const groups = new Map<string, Hit | null>()
    for (const anchor of anchors) {
      const target = needle(anchor.quote)
      if (!target) continue
      if (!groups.has(target)) {
        const range = locate(at, target)
        groups.set(target, range && { keys: [], focused: false, ...range })
      }
      const hit = groups.get(target)
      if (!hit) continue
      if (anchor.focused) hit.keys.unshift(anchor.key)
      else if (!hit.keys.includes(anchor.key)) hit.keys.push(anchor.key)
      hit.focused ||= !!anchor.focused
    }
    const hits = [...groups.values()].filter((hit): hit is Hit => !!hit)
    if (hits.length) wrap(text, hits)
  }
}
