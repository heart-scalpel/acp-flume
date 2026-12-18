import type { Element, ElementContent, Root, Text } from "hast"

export type Tone = "point" | "risk" | "difference"

type Run = { start: number; node: Text; parent: Element; bold: boolean; literal: boolean }
type Passage = { text: string; runs: Run[] }
type Pick = { passage: Passage; start: number; end: number; tone: Tone; score: number; text: string }

const sentences = new Intl.Segmenter("zh", { granularity: "sentence" })

// Index the rendered words, not the Markdown. A single sentence can span
// emphasis, links and inline code, or occur twice in the same answer.
function passages(root: Root) {
  const result: Passage[] = []
  function walk(node: Element, paragraph?: Passage, bold = false, literal = false) {
    const tag = node.tagName
    if (["pre", "blockquote", "del", "script", "style"].includes(tag)) return
    let block = paragraph
    if (tag === "p" || tag === "li" || tag === "td") {
      block = { text: "", runs: [] }
      result.push(block)
    }
    for (const child of node.children) {
      if (child.type === "element") {
        if (block && ["br", "img", "del"].includes(child.tagName)) block.text += "\n"
        walk(child, block, bold || tag === "strong", literal || tag === "code")
      } else if (block && child.type === "text") {
        block.runs.push({
          start: block.text.length,
          node: child,
          parent: node,
          bold: bold || tag === "strong",
          literal: literal || tag === "code",
        })
        block.text += child.value
      }
    }
  }
  for (const child of root.children) if (child.type === "element") walk(child)
  return result
}

// Examples and paraphrases often contain compelling numbers or quotations;
// lifting them out of context could turn them into a purported decision.
const contextOnly =
  /^(?:复述|转述|逐字|例句|示例|举例|具体例句|假设示例|联网情况|记录核对|待核实参考|原话|参考链接|引用原文|第\s*\d+\s*轮[^：:\n]{1,28}[：:]\s*[「“"]|example\b)/i
const label =
  /^(?:核心)?(?:建议|结论|分歧|共识|风险|隐患|争议|影响|要点|原因|结果|做法|关键点|注意|挑战|我的取舍|具体取舍|可落地交互|保留|修正|recommendation|risk|decision|conclusion)(?:[：:]\s*|\s+)/i
const difference =
  /分歧|争议|不同意|反对|相反|主张.+主张|倾向.+(?:而|但|选择|倾向)|一方.+另一方|\b(disagree|dispute|whereas)\b/i
const risk =
  /风险|隐患|丢失|丢了|重复|误删|泄[漏露]|失败|崩溃|卡住|收不到|看不到|多扣|无法|不等于|会错过|\b(risk|lose|lost|duplicate|fails?|crash|missing)\b/i
const action =
  /建议|应该|应当|优先|只需|改为|改成|禁止|不要|必须|允许|保留|取消|点击|点开|按下|显示|自动|手动|改用|选择|需要|才能|可以|不能|\b(should|must|recommend|allow|keep|instead|click|use)\b/i
const condition =
  /如果|一旦|当.+时|只要|只有|除非|否则|即使|之后|之前|才会|以后|[时后前][，、]|因为|导致|因此|\b(when|unless|after|before|if|because)\b/i
const number =
  /(?:\d+(?:\.\d+)?|[一二两三四五六七八九十]+)\s*(?:[%％]|毫秒|秒|分钟|小时|天|次|个|条|人|元|倍|页|[kmgt]b|ms|seconds?|minutes?|hours?|times?)|从.+降到|从.+增加到/i
const reader =
  /用户|读者|对方|屏幕|手机|按钮|页面|浏览器|收件人|\b(users?|readers?|screen|button|browser|recipient)\b/i
const vague =
  /^(?:以上|综上|下面|接下来|总之|我同意|对此|这一点|该方案|这个方案|这种方案|这方面|这很|这样做|这意味着|这时|它们?|上述)|^(?:我|我们)?(?:要|需要|应该|建议)?(?:进一步)?(?:优化|提升|改善|加强|关注)(?:一下|整体|用户)?(?:体验|效率|稳定性|这个问题|可用性|安全性|质量)[。！.]?$/

function candidates(passage: Passage, summary: boolean) {
  const picks: Pick[] = []
  const heading = passage.text.trimStart()
  if (contextOnly.test(heading)) return picks
  const recommendation = /^(?:建议|结论|推荐|决定|recommendation|decision)/i.test(heading)
  let runIndex = 0
  for (const { segment, index } of sentences.segment(passage.text)) {
    const line = segment.trim()
    const text = line.replace(label, "")
    if (text.length < 7 || text.length > 180 || /[？?：:]$|https?:\/\/|^[/#]|^\w+:\/\//i.test(text)) continue
    const han = text.match(/\p{Script=Han}/gu)?.length ?? 0
    if (han > 72 || (han < 5 && text.split(/\s+/).length < 5)) continue
    const start = index + segment.indexOf(text)
    const end = start + text.length
    while ((passage.runs[runIndex + 1]?.start ?? Infinity) <= start) runIndex++
    const first = passage.runs[runIndex]
    if (!first) continue
    let authored = first.bold
    let literal = first.literal
    for (let i = runIndex + 1; i < passage.runs.length; i++) {
      const next = passage.runs[i]
      if (!next || next.start >= end - 1) break
      authored &&= next.bold
      literal &&= next.literal
    }
    if (literal || vague.test(text) || contextOnly.test(line)) continue
    const dispute = difference.test(line) && !/(?:无|没有|不存在)(?:实质|明显|任何)?分歧/.test(line)
    const warning = risk.test(line)
    const instruction = action.test(text)
    const conditional = condition.test(text)
    const measured = number.test(text)
    const specific = /[“「"].{2,25}[”」"]/.test(text)
    if (!/[。！.!][”」"]?$/.test(text) && !conditional && !measured && !specific && !instruction) continue
    if (!authored && !instruction && !dispute && !warning && !measured && !conditional) continue

    // Authored emphasis wins. For legacy answers rank whole sentences, keeping
    // conditions and negations, with a higher bar for a second excerpt.
    let score = authored ? 20 : 0
    if (dispute) score += 5
    if (warning) score += 4
    if (instruction) score += 3
    if (conditional) score += 2
    if (measured) score += 2
    if (specific) score += 2
    if ((instruction || conditional) && reader.test(text)) score += 2
    if (line !== text) score++
    if (summary && recommendation) score += 7
    if (summary && /^共识/.test(heading)) score += 3
    if (text.length >= 15 && text.length <= 55) score++
    if (han > 54) score -= 5
    if (index === 0 && !line.includes("：")) score++
    if (score < 5) continue
    picks.push({
      passage,
      start,
      end,
      text,
      score,
      tone: dispute ? "difference" : warning ? "risk" : "point",
    })
  }
  return picks
}

function wrap(pick: Pick, id: number) {
  for (const { start, node, parent } of pick.passage.runs) {
    const from = Math.max(0, pick.start - start)
    const to = Math.min(node.value.length, pick.end - start)
    if (from >= to) continue
    const parts: ElementContent[] = []
    if (from) parts.push({ type: "text", value: node.value.slice(0, from) })
    parts.push({
      type: "element",
      tagName: "mark",
      properties: { dataPick: id, dataTone: pick.tone },
      children: [{ type: "text", value: node.value.slice(from, to) }],
    })
    if (to < node.value.length) parts.push({ type: "text", value: node.value.slice(to) })
    parent.children.splice(parent.children.indexOf(node), 1, ...parts)
  }
}

export function highlightSentences({ summary = false } = {}) {
  return (tree: Root) => {
    const blocks = passages(tree)
    const ranked = blocks.flatMap((block) => candidates(block, summary)).sort((a, b) => b.score - a.score)
    const best = ranked[0]
    if (!best) return
    wrap(best, 0)
    if (blocks.reduce((n, block) => n + block.text.length, 0) < 145) return
    const next = ranked.find(
      (item) =>
        item.passage !== best.passage &&
        item.text !== best.text &&
        item.score >= 7 &&
        item.tone !== best.tone,
    )
    if (next) wrap(next, 1)
  }
}
