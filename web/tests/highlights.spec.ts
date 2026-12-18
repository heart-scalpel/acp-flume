import { expect, test } from "@playwright/test"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import Prose from "../src/Prose"

function answer(text: string, summary = false) {
  return renderToStaticMarkup(createElement(Prose, { id: "reply", agent: "codex", when: 0, text, summary }))
}

test("A short authored conclusion takes precedence over numbers and warnings", () => {
  const sentence = "先等 3 秒再发。"
  const content = answer(
    [
      "风险：如果对方已经收到，再自动发送 3 次会导致消息重复。",
      `**${sentence}**`,
      "例句：点击三次会丢失所有数据。",
    ].join("\n\n"),
    true,
  )
  expect(content).toContain(`<strong><mark data-pick="0" data-tone="point">${sentence}</mark></strong>`)
  expect(content.match(/<mark /g)).toHaveLength(1)
})

test("Legacy summaries keep the recommended action and its condition together", () => {
  const sentence = "只有服务器确认没收到，才允许点“重发”。"
  const content = answer(
    [
      "**共识**：连续断网 3 次后退出再打开，草稿仍然保留。",
      "**分歧**：一方希望自动续传，另一方要求手动发送。",
      `**建议**：先核对。${sentence}`,
      "补充说明。".repeat(18),
    ].join("\n\n"),
    true,
  )
  expect(content).toContain(`<mark data-pick="0" data-tone="point">${sentence}</mark>`)
  expect(content).toContain('data-pick="1" data-tone="difference"')
  expect(content.match(/<mark /g)).toHaveLength(2)
})

test("An emphasized title, an attributed example and repeated prose keep their meaning", () => {
  const repeated = "If the connection drops, keep the draft until the user clicks Send."
  const content = answer(
    [
      "**最终方案与具体取舍说明**",
      "**第 3 轮复述**：「如果网络中断 3 秒，会自动重发。」",
      repeated,
      `**${repeated}**`,
    ].join("\n\n"),
  )
  expect(content).toContain(`<p>${repeated}</p>`)
  expect(content).toContain(`<strong><mark data-pick="0" data-tone="point">${repeated}</mark></strong>`)
  expect(content.match(/<mark /g)).toHaveLength(1)
})
