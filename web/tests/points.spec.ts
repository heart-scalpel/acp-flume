import { expect, test } from "@playwright/test"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import type { Round } from "../src/contract"
import { summaryOf } from "../src/discussionState"
import Prose from "../src/Prose"
import { haystack, needle, parsePoints, readable } from "../src/points"

function render(text: string, anchors: { key: string; quote: string }[]) {
  return renderToStaticMarkup(createElement(Prose, { text, anchors }))
}

test("Only the authored 结论要点 section becomes findings, capped at five", () => {
  const text = [
    "先把草稿留在本机，联网后再发送。",
    "",
    "**结论要点**",
    "- 【已核实】草稿不会丢。——claude：「草稿保存在本机」",
    "",
    "- 【有分歧】是否自动重发。——claude：「联网后自动重发」；agy：「由用户手动确认」",
    ...Array.from({ length: 6 }, (_, i) => `- 【未核实】第 ${i} 条。——agy：「原句 ${i}」`),
    "以上供参考。",
  ].join("\n")
  const parsed = parsePoints(text)
  const points = parsed?.points
  expect(parsed?.body).toContain("以上供参考。")
  expect(parsed?.body).toContain("第 5 条")
  expect(parsed?.body).not.toContain("草稿不会丢。")
  expect(points).toHaveLength(5)
  expect(points?.[0]).toEqual({
    status: "conclusion",
    claim: "草稿不会丢。",
    citations: [{ agent: "claude", quote: "草稿保存在本机" }],
  })
  expect(points?.[1]?.citations).toEqual([
    { agent: "claude", quote: "联网后自动重发" },
    { agent: "agy", quote: "由用户手动确认" },
  ])
  expect(parsePoints("**结论**：没有固定格式的旧综合。")).toBeNull()
  expect(parsePoints("结论要点\n- 【很重要】格式不对。——agy：「原句」")?.points).toEqual([])
})

test("A change of mind points to the stated invitation, even when the author repeats the old claim", () => {
  const round: Round = {
    brief: "injected",
    host: null,
    summary: { id: "job", status: "completed", turn_id: "turn", receipt: null, error: null, bundle: null },
    posts: ["可以自动重发。", "原说可以自动重发。现在要先查回执。", "后续才补的记录。"].map((text, i) => ({
      request: { id: `q${i}`, question: "怎样重试？", to: "claude", epoch: 1 },
      created_at: i,
      replies: [
        {
          id: `r${i}`,
          agent: "claude",
          text,
          status: "completed",
          sync: "injected",
          updated_at: i + 1,
          error: null,
          actual: null,
          preset: null,
        },
      ],
      dispatch: null,
      notice: "injected",
      reading: null,
      stage: 0,
    })),
  }
  const read = (...lines: string[]) =>
    summaryOf(round, {
      id: "turn",
      client_id: "job",
      question: "",
      answer: ["结论要点", ...lines].join("\n"),
      created_at: 2,
      completed_at: 2,
      status: "completed",
    }).points[0]
  const point = read(
    "- 【建议】先查回执。",
    "  依据：重试前需要知道是否已发送。——claude#2：「现在要先查回执。」",
    "  改判：原建议直接重发，现改为先查回执。——claude#1：「可以自动重发。」；claude#2：「现在要先查回执。」",
  )
  expect(read("- 【已核实】无需查回执。——claude#2：「现在要先查回执。」")?.status).toBe("conclusion")
  expect(point?.citations.map((c) => [c.reason?.label, c.answer])).toEqual([
    ["依据", "r1"],
    ["改判", "r0"],
    ["改判", "r1"],
  ])
  for (const missing of [
    "claude#1：「现在要先查回执。」",
    "agy#2：「现在要先查回执。」",
    "claude#3：「后续才补的记录。」",
    "claude：「可以自动重发。」",
  ]) {
    const unsupported = read(`- 【已核实】不会重发。——${missing}`)
    expect(unsupported?.status).toBe("unverified")
    expect(unsupported?.citations[0]?.answer).toBeUndefined()
  }
  expect(read("- 【结论】已送达。", "依据：没有原文")).toBeUndefined()
})

test("Overlapping citations keep the focused quote addressable without nesting marks", () => {
  const html = renderToStaticMarkup(
    createElement(Prose, {
      text: "先保留草稿再发送，保留原话。",
      anchors: [
        { key: "target", quote: "草稿再发送", focused: true },
        { key: "prior", quote: "先保留草稿" },
        { key: "same", quote: "草稿再发送" },
        { key: "end", quote: "保留原话" },
      ],
    }),
  )
  const marks = [...html.matchAll(/<mark data-quote="([^"]+)"( data-focused="true")?[^>]*>([^<]*)<\/mark>/g)]
  expect(marks.map(([, keys, focused, text]) => [keys, !!focused, text])).toEqual([
    ["prior", false, "先保留"],
    ["target same prior", true, "草稿"],
    ["target same", true, "再发送"],
    ["end", false, "保留原话"],
  ])
  expect(html.match(/tabindex="0"/g)).toHaveLength(3)
})

test("A citation is marked only where its exact words appear, across Markdown", () => {
  const html = render(
    [
      "背景说明。",
      "断网时把草稿保存在`本机`，联网后再点[发送](https://example.org)。",
      "断网时也可能重复发送。",
    ].join("\n\n"),
    [
      { key: "q0-0", quote: "把草稿保存在本机，联网后再点发送" },
      { key: "q1-0", quote: "原文里没有这句话" },
    ],
  )
  const marked = [...html.matchAll(/<mark data-quote="q0-0"[^>]*>([^<]*)<\/mark>/g)].map((m) => m[1]).join("")
  expect(marked).toBe("把草稿保存在本机，联网后再点发送")
  expect(html).toMatch(/<code><mark data-quote="q0-0"[^>]*tabindex="-1"[^>]*>本机<\/mark><\/code>/)
  expect(html).not.toContain("q1-0")
  expect(html.match(/<p>/g)).toHaveLength(3)
  expect(render("断网时也可能重复发送。", [])).not.toContain("<mark")
})

test("Reviewer 「」 inside a quote, loose dashes and bold labels still parse", () => {
  const text = [
    "正文。",
    "结论要点",
    "- **【已核实】** 恢复只读 INDEX — 和 inbox（对照了仓库）——claude：「只需要读 INDEX 和 inbox。如果某条「在用」超过 60 天」；agy：「保留失败实验」。",
    "- 【未核实】上限改为 6.4 万字符--agy：「上限 64,000」",
  ].join("\n")
  const points = parsePoints(text)?.points
  expect(points).toHaveLength(2)
  expect(points?.[0]?.claim).toBe("恢复只读 INDEX — 和 inbox（对照了仓库）")
  expect(points?.[0]?.citations).toEqual([
    { agent: "claude", quote: "只需要读 INDEX 和 inbox。如果某条「在用」超过 60 天" },
    { agent: "agy", quote: "保留失败实验" },
  ])
  expect(points?.[1]?.citations).toEqual([{ agent: "agy", quote: "上限 64,000" }])
})

test("Folding forgives typography and Markdown, never changed words", () => {
  const reply = [
    "## 结论",
    "- 默认上限：**96,000** 字符，见 [配置](https://example.org/x)。",
    "> 他说“先原画再拆动作”，Claude 同意。",
    "1. 第一条",
    "2. 第二条",
  ].join("\n")
  const source = haystack(reply)
  for (const quote of [
    "默认上限:96,000 字符，见配置。",
    "他说「先原画再拆动作」，claude 同意",
    "第一条第二条",
    "结论默认上限",
  ])
    expect(source, quote).toContain(needle(quote))
  for (const quote of ["默认上限：64,000 字符", "他说先画再拆动作", "第一条，第二条"])
    expect(source, quote).not.toContain(needle(quote))
  expect(needle("。」")).toBe("")
  expect(readable("但**反对**立正，见 [C 图](https://x) 与 `paw()`")).toBe("但反对立正，见 C 图 与 paw()")
  expect(readable("面积 2*3 与 a_b")).toBe("面积 2*3 与 a_b")
})

test("A quote spanning list items is highlighted where the reader sees it", () => {
  const html = render("前言\n\n- 第一条要点\n- 第二条要点\n\n结尾", [
    { key: "k", quote: "第一条要点第二条要点。" },
  ])
  const marked = [...html.matchAll(/<mark data-quote="k"[^>]*>([^<]*)<\/mark>/g)].map((m) => m[1])
  expect(marked).toEqual(["第一条要点", "第二条要点"])
  expect(html.match(/tabindex="0"/g)).toHaveLength(1)
})
