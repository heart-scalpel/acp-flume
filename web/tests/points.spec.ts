import { expect, test } from "@playwright/test"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import Prose from "../src/Prose"
import { parsePoints } from "../src/points"

function render(text: string, anchors: { key: string; quote: string }[]) {
  return renderToStaticMarkup(createElement(Prose, { id: "reply", when: 0, text, anchors }))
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
  const points = parsePoints(text)
  expect(points).toHaveLength(5)
  expect(points?.[0]).toEqual({
    status: "verified",
    claim: "草稿不会丢。",
    citations: [{ agent: "claude", quote: "草稿保存在本机" }],
  })
  expect(points?.[1]?.citations).toEqual([
    { agent: "claude", quote: "联网后自动重发" },
    { agent: "agy", quote: "由用户手动确认" },
  ])
  expect(parsePoints("**结论**：没有固定格式的旧综合。")).toBeNull()
  expect(parsePoints("结论要点\n- 【很重要】格式不对。——agy：「原句」")).toEqual([])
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
  const marked = [...html.matchAll(/<mark data-quote="q0-0">([^<]*)<\/mark>/g)].map((m) => m[1]).join("")
  expect(marked).toBe("把草稿保存在本机，联网后再点发送")
  expect(html).toContain('<code><mark data-quote="q0-0">本机</mark></code>')
  expect(html).not.toContain("q1-0")
  expect(html.match(/<p>/g)).toHaveLength(3)
  expect(render("断网时也可能重复发送。", [])).not.toContain("<mark")
})
