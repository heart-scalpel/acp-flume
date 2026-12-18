import { execFileSync } from "node:child_process"
import { randomUUID } from "node:crypto"
import { resolve } from "node:path"
import { expect, type Page, test } from "@playwright/test"

import { isSession } from "../src/validate.cjs"

const origin = "11111111-1111-4111-8111-111111111111"
const errors = new WeakMap<Page, string[]>()

function runSkill(thread: string, args: string[], input = ""): unknown {
  const skill = resolve("../skills/acp-flume/scripts/flume")
  const result = execFileSync(skill, ["--port", "21728", ...args], {
    input,
    cwd: "../..",
    encoding: "utf8",
    env: { ...process.env, CODEX_THREAD_ID: thread, FLUME_DESK_MODE: "auto" },
    stdio: ["pipe", "pipe", "pipe"],
  })
  return JSON.parse(result)
}

function watch(page: Page, issues: string[]) {
  page.on("pageerror", (e) => issues.push(e.message))
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") issues.push(m.text())
  })
  page.on("requestfailed", (r) => issues.push(`${r.url()} ${r.failure()?.errorText}`))
  page.on("response", (r) => {
    if (r.status() >= 400) issues.push(`${r.status()} ${r.url()}`)
  })
}

test.beforeEach(async ({ page }) => {
  const issues: string[] = []
  errors.set(page, issues)
  watch(page, issues)
})
test.afterEach(async ({ page }) => {
  expect(errors.get(page)).toEqual([])
})

async function ask(page: Page, value: string) {
  await page.getByRole("textbox", { name: "输入问题" }).fill(value)
  await page.getByRole("button", { name: "发送问题" }).click()
}
async function fits(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  const submit = await page.getByRole("button", { name: "发送问题" }).boundingBox()
  expect(submit).not.toBeNull()
  if (submit) expect(submit.x + submit.width).toBeLessThanOrEqual(page.viewportSize()?.width ?? 0)
}

test("Select context, open a session, carry memory and return to an existing or new Codex chat", async ({
  page,
}, testInfo) => {
  await page.goto("/")
  await expect(page.getByRole("heading", { name: "选择协作助手" })).toBeVisible()
  await expect(page.getByRole("button", { name: "发送问题" })).toBeDisabled()
  await page.getByRole("button", { name: /agy/ }).click()
  await page.getByRole("button", { name: "补充上下文" }).click()
  await page.getByRole("textbox", { name: "上下文内容" }).fill("只分析上传失败的反馈")
  await page.getByRole("button", { name: "保存" }).click()
  const field = page.getByRole("textbox", { name: "输入问题" })
  await field.fill("给出两个方案")
  await field.press("Shift+Enter")
  await expect(field).toHaveValue("给出两个方案\n")
  await field.press("Enter")
  await expect(page.locator(".prose")).toContainText("只分析上传失败的反馈")
  await expect(page.locator(".prose")).not.toContainText("private reasoning")
  await page.locator("summary").click()
  await expect(page.locator(".attached div")).toHaveText("只分析上传失败的反馈")
  await expect(page.locator(".question")).not.toContainText("private reasoning")
  const url = page.url()
  const reopened = await page.context().newPage()
  const issues = errors.get(page)
  if (issues) watch(reopened, issues)
  await reopened.goto(url)
  await expect(reopened.locator(".prose")).toHaveCount(1)
  await ask(reopened, "recall")
  await expect(page.locator(".prose")).toHaveCount(2)
  await expect(page.locator(".prose").last()).toContainText("给出两个方案")
  await expect(page).toHaveURL(url)
  await page.getByRole("button", { name: "回传", exact: true }).last().click()
  await expect(page.getByRole("button", { name: "确认回传" })).toBeDisabled()
  await expect(page.getByRole("button", { name: /发起会话/ })).toBeVisible()
  await page.getByRole("searchbox", { name: "搜索已有 Codex 聊天" }).fill("交互")
  await page.getByRole("button", { name: /交互方案讨论/ }).click()
  await page.getByRole("button", { name: "确认回传" }).click()
  await expect(page.locator(".receipt")).toContainText("已排队")
  await expect(page.locator(".receipt a")).toHaveAttribute(
    "href",
    "codex://threads/22222222-2222-4222-8222-222222222222",
  )
  await page.getByRole("button", { name: "回传", exact: true }).last().click()
  await expect(page.getByRole("button", { name: /交互方案讨论/ })).toBeDisabled()
  await page.getByRole("button", { name: /新建 Codex 聊天/ }).click()
  await page.getByRole("button", { name: "确认回传" }).click()
  await expect(page.locator(".receipt").last()).toContainText("已发送")
  await page.screenshot({ path: testInfo.outputPath("handoff.png") })
  await page.getByRole("button", { name: "新建会话" }).click()
  await expect(page.locator(".composer textarea")).toBeEmpty()
  await page.getByRole("searchbox", { name: "搜索会话" }).fill("没有这个会话")
  await expect(page.getByText("没有匹配的会话")).toBeVisible()
  await page.getByRole("button", { name: "清空搜索" }).click()
  await page.locator(".side-item").filter({ hasText: "给出两个方案" }).click()
  await expect(page.locator(".receipt")).toHaveCount(2)
})

test("Codex tool to live Web and back, even when the user moves to a different session", async ({
  page,
}, testInfo) => {
  await page.goto("/")
  await expect(page.getByText("本机服务在线")).toBeVisible()
  runSkill(origin, ["ask", "claude", "--title", "跨聊天联动"], "对比这两种方法\n仅带必要背景")
  await page.locator(".side-item").filter({ hasText: "跨聊天联动" }).click()
  await expect(page.getByText("发起聊天已接收")).toBeVisible()
  await expect(page.getByRole("link", { name: "打开发起聊天" })).toHaveAttribute(
    "href",
    `codex://threads/${origin}`,
  )
  await expect(page.getByRole("button", { name: "回传位置，发起聊天" })).toBeVisible()
  await ask(page, "recall")
  await expect(page.locator(".prose").last()).toContainText("仅带必要背景")
  await expect(page.locator(".receipt").last()).toContainText("已排队")
  await page.getByRole("button", { name: "回传位置，发起聊天" }).click()
  await page.getByRole("button", { name: /交互方案讨论/ }).click()
  await page.screenshot({ path: testInfo.outputPath("routes.png") })
  await page.getByRole("button", { name: "确认", exact: true }).click()
  await ask(page, "换一个角度")
  await page.getByRole("button", { name: "新建会话" }).click()
  await expect(page.getByRole("heading", { name: "选择协作助手" })).toBeVisible()
  await page.locator(".side-item").filter({ hasText: "跨聊天联动" }).click()
  await expect(page.locator(".receipt").last()).toContainText("已排队 · 交互方案讨论")
  const sessionId = new URL(page.url()).hash.slice(1)
  function read(thread: string, ...extra: string[]) {
    const data = runSkill(thread, ["read", sessionId, ...extra])
    if (!isSession(data)) throw new Error("Bad read response")
    return data.turns
  }
  expect(read(origin)).toHaveLength(1)
  const history = read(origin, "--limit", "8")
  expect(history).toHaveLength(3)
  expect(history[0]?.request).not.toHaveProperty("context")
  const received = read("22222222-2222-4222-8222-222222222222", "--limit", "8")
  expect(received.map((turn) => turn.request.question)).toEqual(["换一个角度"])
  await page.getByRole("button", { name: "会话详情" }).click()
  await expect(page.getByRole("dialog")).toContainText(origin)
  await page.keyboard.press("Escape")
  await expect(page.getByRole("dialog")).toHaveCount(0)
})

test("Cancellation removes preview text and failed turns are recoverable", async ({ page }) => {
  await page.goto("/")
  await ask(page, "sleep")
  await expect(page.locator(".preview")).toHaveText("working")
  await page.getByRole("button", { name: "停止回复" }).click()
  await expect(page.getByText("已停止回复")).toBeVisible()
  await expect(page.locator(".preview")).toHaveCount(0)
  await ask(page, "partial")
  await expect(page.getByText(/未收到完整回复/)).toBeVisible()
  await expect(page.getByRole("button", { name: "回传", exact: true })).toHaveCount(0)
  await ask(page, "重新开始")
  await expect(page.locator(".prose")).toContainText("重新开始")
  await expect(page.locator(".prose")).not.toContainText("partial")
})

test("Mobile composer, keyboard, drawer and dialogs fit small screens", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 375, height: 812 })
  await page.emulateMedia({ reducedMotion: "reduce" })
  await page.goto("/")
  await page.getByRole("button", { name: /Claude/ }).click()
  await fits(page)
  await page.screenshot({ path: testInfo.outputPath("mobile.png") })
  await page.getByRole("button", { name: "协作指南" }).click()
  await expect(page.getByRole("dialog")).toContainText("$acp-flume")
  await page.keyboard.press("Escape")
  await page.getByRole("button", { name: "切换侧栏" }).click()
  await page.getByRole("button", { name: "新建会话" }).click()
  await expect(page.getByRole("dialog")).toHaveCount(0)
  await ask(page, "手机端问题")
  await expect(page.locator(".prose")).toContainText("手机端问题")
  await page.setViewportSize({ width: 812, height: 375 })
  await fits(page)
  await page.getByRole("button", { name: "补充上下文" }).click()
  await page.getByRole("textbox", { name: "上下文内容" }).fill("横屏")
  await page.getByRole("button", { name: "保存" }).click()
  await expect(page.getByRole("button", { name: /上下文 · 2 字/ })).toBeVisible()
})

test("A missing queue acknowledgement keeps the answer and allows a different destination", async ({
  page,
}) => {
  await page.goto("/#workspace")
  await expect(page.getByRole("heading", { name: "选择协作助手" })).toBeVisible()
  await page.getByRole("button", { name: "回传位置，仅在 Web" }).click()
  await page.getByRole("button", { name: /异常队列/ }).click()
  await page.getByRole("button", { name: "确认", exact: true }).click()
  await ask(page, "保留这条回复")
  await expect(page.locator(".receipt")).toContainText("回传待核对")
  await expect(page.locator(".receipt a")).toHaveAttribute(
    "href",
    "codex://threads/44444444-4444-4444-8444-444444444444",
  )
  await expect(page.locator(".prose")).toContainText("保留这条回复")
  await page.getByRole("button", { name: "回传", exact: true }).click()
  await expect(page.getByRole("dialog").getByRole("button", { name: /异常队列/ })).toBeDisabled()
  await page.getByRole("button", { name: /新建 Codex 聊天/ }).click()
  await page.getByRole("button", { name: "确认回传" }).click()
  await expect(page.locator(".receipt").last()).toContainText("已发送")
  await expect(page.locator(".prose")).toHaveCount(1)
  await page.getByRole("button", { name: "回传", exact: true }).click()
  await expect(page.getByRole("button", { name: /新建 Codex 聊天/ })).toBeDisabled()
  await page.keyboard.press("Escape")
})

test("Background requests made from outside the project return to the originating chat once", async ({
  page,
}) => {
  await page.goto("/")
  await expect(page.getByText("本机服务在线")).toBeVisible()
  const request = randomUUID()
  const args = ["ask", "agy", "--background", "--title", "后台评审", "--request-id", request]
  const enqueued = runSkill(origin, args, "仅评审方案")
  expect(runSkill(origin, args, "仅评审方案")).toEqual(enqueued)
  await page.locator(".side-item").filter({ hasText: "后台评审" }).click()
  await expect(page.locator(".receipt")).toContainText("已排队 · 发起会话")
  await expect(page.locator(".prose")).toHaveCount(1)
  expect(enqueued).toEqual({
    url: page.url(),
    session_id: new URL(page.url()).hash.slice(1),
    turn_id: request,
  })
})

test("An open Codex chat receives both originals with one summary and stops spinning", async ({
  page,
}, testInfo) => {
  await page.goto("/#topic/new")
  await page.getByRole("textbox", { name: "讨论标题" }).fill("桌面保持打开")
  await page.getByRole("textbox", { name: "讨论消息" }).fill("live discussion")
  await page.getByRole("button", { name: "发起讨论" }).click()
  const progress = page.locator(".progress-note")
  await expect(progress).toContainText("收集中")
  await expect(progress.locator(".spinner")).toHaveCount(1)
  await expect(progress).toContainText("已综合", { timeout: 12000 })
  await expect(progress).toContainText("2/2 已回复")
  await expect(page.getByText("已随消息送达 Codex", { exact: true })).toHaveCount(2)
  await expect(page.getByRole("heading", { name: "Codex 综合" })).toHaveCount(1)
  await expect(page.locator(".round-title")).toHaveText("第 1 轮 · 已综合")
  await expect(page.locator(".sync-wait, .progress-note .spinner")).toHaveCount(0)
  const row = page.getByRole("button", { name: /桌面保持打开.*已综合/ })
  await expect(row).toBeVisible()
  await expect(row.locator(".spinner")).toHaveCount(0)
  await expect(page.getByText(/以下是本轮尚未送达/)).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath("open-desktop.png") })
  const reopened = await page.context().newPage()
  const issues = errors.get(page)
  if (issues) watch(reopened, issues)
  await reopened.goto(page.url())
  await expect(reopened.getByRole("heading", { name: "Codex 综合" })).toHaveCount(1)
  await expect(reopened.getByText("已随消息送达 Codex", { exact: true })).toHaveCount(2)
})

test("A discussion streams both reviewers, handles an interjection, mirrors the same thread and revises in place", async ({
  page,
}, testInfo) => {
  await page.goto("/")
  await page.getByRole("button", { name: "新建讨论" }).click()
  await expect(page.getByRole("heading", { name: "发起实时讨论" })).toBeVisible()
  await page.getByRole("textbox", { name: "讨论标题" }).fill("实时讨论验证")
  const input = page.getByRole("textbox", { name: "讨论消息" })
  await input.fill("live discussion")
  await page.screenshot({ path: testInfo.outputPath("start.png") })
  await page.getByRole("button", { name: "发起讨论" }).click()
  await expect(page).toHaveURL(/#topic\/[0-9a-f-]+$/)
  const chat = page.getByRole("link", { name: "打开 Codex" })
  await expect(chat).toHaveAttribute("href", /^codex:\/\/threads\//)
  const id = await chat.getAttribute("href")
  await expect(page.getByText("正在整理意见", { exact: true }).first()).toBeVisible()
  await expect(page.getByText("全员可见 · 无人需要回答")).toBeVisible()
  await page.getByRole("button", { name: "Codex", exact: true }).click()
  await input.fill("有没有遗漏？")
  await page.getByRole("button", { name: "发送给 Codex" }).click()
  const reopened = await page.context().newPage()
  const issues = errors.get(page)
  if (issues) watch(reopened, issues)
  await reopened.goto(page.url())
  await expect(reopened.getByText("有没有遗漏？", { exact: true })).toBeVisible()
  await expect(page.getByRole("heading", { name: "Codex 综合" })).toHaveCount(1, { timeout: 15000 })
  await expect(reopened.getByRole("heading", { name: "Codex 综合" })).toBeInViewport()
  await expect(page.getByText("已写入 Codex 上下文")).toHaveCount(2)
  await expect(page.locator(".prose").filter({ hasText: "有没有遗漏" })).toHaveCount(1)
  await input.fill("@unknown 看看引用")
  await expect(page.getByRole("button", { name: "发布", exact: true })).toBeDisabled()
  await page.getByRole("button", { name: "引用", exact: true }).first().click()
  await expect(page.getByRole("dialog")).toBeVisible()
  await page.getByRole("button", { name: "取消" }).click()
  await expect(page.getByRole("button", { name: "移除上下文" })).toHaveCount(0)
  const claude = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Claude" }) })
  await claude
    .locator(".prose p")
    .first()
    .evaluate((p) => {
      const text = p.firstChild
      if (!text?.textContent) throw new Error("Missing Claude text")
      const start = text.textContent.indexOf("live discussion")
      window.getSelection()?.setBaseAndExtent(text, start, text, start + "live discussion".length)
    })
  await claude.getByRole("button", { name: "引用", exact: true }).click()
  await expect(page.getByRole("textbox", { name: "上下文内容" })).toHaveValue(
    "引用 Claude 的回复\nlive discussion",
  )
  await page.getByRole("button", { name: "保存" }).click()
  await input.fill("@agy 看看引用")
  await page.getByRole("button", { name: "发送给 agy" }).click()
  await expect(reopened.getByText("已写入 Codex 上下文")).toHaveCount(3, { timeout: 10000 })
  await expect(page.getByRole("heading", { name: "Codex 综合" })).toHaveCount(1)
  await expect(page.getByText("已写入 Codex 上下文").last()).toBeInViewport()
  await page
    .getByRole("button", { name: /回答依据/ })
    .last()
    .click()
  const evidence = page.getByRole("dialog")
  await expect(evidence.getByRole("heading", { name: "本次回答依据" })).toBeVisible()
  await expect(evidence.getByText("Codex 综合", { exact: true })).toBeVisible()
  await expect(evidence.getByText("Claude", { exact: true })).toBeVisible()
  await page.keyboard.press("Escape")
  await page.screenshot({ path: testInfo.outputPath("discussion.png"), animations: "disabled" })
  await page.setViewportSize({ width: 375, height: 812 })
  await expect(chat).toBeVisible()
  await page.getByRole("button", { name: "新一轮", exact: true }).click()
  await input.fill("修改目标")
  await page.screenshot({ path: testInfo.outputPath("discussion-mobile.png"), animations: "disabled" })
  await page.getByRole("button", { name: "开始新一轮" }).click()
  await expect(reopened.getByRole("heading", { name: "Codex 综合" })).toHaveCount(2, { timeout: 15000 })
  await expect(page.getByRole("heading", { name: "Codex 综合" })).toHaveCount(2)
  await expect(chat).toHaveAttribute("href", id ?? "")
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})

test("Start and continue the same discussion via the Codex skill", async ({ page }) => {
  await page.goto("/")
  await expect(page.getByText("本机服务在线")).toBeVisible()
  const request = randomUUID()
  const args = ["discuss", "claude", "agy", "--title", "来自技能的讨论", "--request-id", request]
  runSkill(origin, args, "讨论任务\n必要背景")
  await page.locator(".side-item").filter({ hasText: "来自技能的讨论" }).click()
  await expect(page.getByRole("heading", { name: "Codex 综合" })).toHaveCount(1, { timeout: 10000 })
  const chat = await page.getByRole("link", { name: "打开 Codex" }).getAttribute("href")
  if (!chat) throw new Error("missing Codex link")
  runSkill(chat.split("/").at(-1) ?? "", ["post", "--to", "claude"], "指定追问")
  await expect(page.getByText("指定追问", { exact: true })).toBeVisible()
  await expect(page.getByText("已写入 Codex 上下文")).toHaveCount(3, { timeout: 10000 })
  await expect(page.getByRole("heading", { name: "Codex 综合" })).toHaveCount(1)
  await expect(page).toHaveURL(`/#topic/${request}`)
})

test("Public posts stay quiet while delegated reviews are paused, including in a new tab", async ({
  page,
}) => {
  await page.goto("/#topic/new")
  const input = page.getByRole("textbox", { name: "讨论消息" })
  await page.getByRole("button", { name: "Codex 主持两轮互评", exact: true }).click()
  await input.fill("live discussion")
  await page.getByRole("button", { name: "发起讨论" }).click()
  await page.getByRole("button", { name: "暂停主持" }).click()
  await expect(page.locator(".progress-note")).toContainText("主持已暂停")
  await expect(page.locator(".progress-note .spinner")).toHaveCount(0)
  const viewer = await page.context().newPage()
  const issues = errors.get(page)
  if (issues) watch(viewer, issues)
  await viewer.goto(page.url())
  await expect(viewer.locator(".progress-note")).toContainText("主持已暂停")
  await expect(viewer.locator(".progress-note .spinner")).toHaveCount(0)
  await expect(page.getByText("已写入 Codex 上下文")).toHaveCount(2)
  await input.fill("只确认清单，正文引用 @agy")
  await page.getByRole("button", { name: "更新共同要求" }).click()
  await page.getByRole("button", { name: "发布", exact: true }).click()
  await expect(page.getByText("Web · 仅发布 · 更新共同要求")).toBeVisible()
  await expect(page.getByText("依据此前的共同要求，后续已更新")).toHaveCount(2)
  await expect(page.getByRole("article")).toHaveCount(2)
  await viewer.getByRole("button", { name: "继续主持" }).click()
  await expect(page.getByRole("heading", { name: "Codex 综合", exact: true })).toHaveCount(1, {
    timeout: 30000,
  })
  await expect(page.getByRole("heading", { name: "Codex 主持", exact: true })).toHaveCount(2)
  await expect(page.getByText("已写入 Codex 上下文")).toHaveCount(6)
  await page.setViewportSize({ width: 375, height: 568 })
  await page
    .getByRole("button", { name: /回答依据/ })
    .last()
    .click()
  const evidence = page.getByRole("dialog", { name: "本次回答依据" })
  const reference = evidence.locator("details").last()
  await reference.locator("summary").click()
  await reference.locator("div").scrollIntoViewIfNeeded()
  await expect(reference.locator("div")).toBeInViewport()
  await expect(evidence.getByText(/展开条目可查看完整原文/)).toBeInViewport({ ratio: 1 })
  const close = evidence.getByRole("button", { name: "关闭" })
  await expect(close).toBeInViewport({ ratio: 1 })
  await close.click()
  await expect(evidence).toHaveCount(0)
  await expect(page.getByRole("button", { name: "仅发布", exact: true })).toHaveAttribute(
    "aria-pressed",
    "true",
  )
})

test("Highlights skip abstract labels, examples, quoted code and unfinished answers", async ({ page }) => {
  await page.goto("/")
  const empty = [
    "# 如果超时会重复扣款，不能只看这个标题",
    "**结论**：需要进一步提升用户体验。",
    "举例：上传 5 次失败后，可能会丢失所有文件。",
    "> 如果用户点击两次就会重复发送。",
    "```text\n将任务重试 3 次会导致重复发送。\n```",
  ].join("\n\n")
  await ask(page, empty)
  await expect(page.locator(".prose pre")).toHaveCount(1)
  await expect(page.locator("mark")).toHaveCount(0)
  const toggle = page.getByRole("button", { name: "重点摘录" })
  await toggle.click()
  await expect(page.locator(".reading-panel")).toContainText("还没有重点")
  await ask(page, "sleep")
  await expect(page.locator(".preview")).toHaveText("working")
  await expect(page.locator(".excerpt")).toHaveCount(0)
  await page.getByRole("button", { name: "停止回复" }).click()
  await expect(page.getByText("已停止回复")).toBeVisible()
  await page.getByRole("button", { name: "新建会话" }).click()
  await expect(toggle).toHaveCount(0)
  const sentence = "如果文件超过 5 MB，上传会失败，原文件不会丢失。"
  await ask(page, `**风险**：${sentence}\n\n补充材料。`)
  await expect(page.locator(".excerpt-text")).toHaveText(sentence)
  await expect(page.locator(".prose mark[data-tone=risk]")).toHaveText(sentence)
  const reopened = await page.context().newPage()
  const issues = errors.get(page)
  if (issues) watch(reopened, issues)
  await reopened.goto(page.url())
  await expect(reopened.locator(".excerpt-text")).toHaveText(sentence)
  const eye = page.getByRole("button", { name: "原文高亮" })
  await eye.click()
  await expect(page.locator(".prose mark")).toHaveCSS("background-image", "none")
  await eye.click()
  await expect(page.locator(".prose mark")).not.toHaveCSS("background-image", "none")
  await page.getByRole("button", { name: "收起重点" }).click()
  await expect(toggle).toHaveAttribute("aria-expanded", "false")
  await expect(page.locator(".prose mark")).toBeVisible()
  await page.getByRole("button", { name: "新建会话" }).click()
  await expect(page.locator(".reading-panel, .prose mark")).toHaveCount(0)
})

test("Highlights follow the right speaker across Markdown, filters, quotes and mobile jumps", async ({
  page,
}, testInfo) => {
  await page.goto("/#topic/new")
  const input = page.getByRole("textbox", { name: "讨论消息" })
  const action = "手机断网时，把草稿保存在本机，联网后再点发送。"
  const choice = "Claude 主张联网后自动重发，agy 主张由用户手动确认。"
  const prompt = [
    "**手机断网时，把草稿保存在`本机`，联网后再点[发送](https://example.org/send)。**",
    `**分歧**：${choice}`,
    "说明材料。".repeat(60),
    "示例：如果 10 秒后重试就会重复出现消息。",
  ].join("\n\n")
  await input.fill(prompt)
  await page.getByRole("button", { name: "发起讨论" }).click()
  const panel = page.getByRole("complementary", { name: "重点摘录" })
  await expect(panel.locator(".excerpt")).toHaveCount(4, { timeout: 12000 })
  await expect(page.getByRole("heading", { name: "Codex 综合" })).toHaveCount(1, { timeout: 15000 })
  await expect(page.locator(".question mark, .preview mark")).toHaveCount(0)
  const first = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Claude" }) })
  const marks = first.locator(".prose mark[data-tone=point]")
  await expect(marks).toHaveCount(5)
  await expect(first.locator(".prose a")).toHaveAttribute("href", "https://example.org/send")
  await expect(first.locator(".prose code mark")).toHaveText("本机")
  expect((await marks.allTextContents()).join("")).toBe(action)
  await panel.getByRole("button", { name: "分歧", exact: true }).click()
  await expect(panel.locator(".excerpt-text")).toHaveText([choice, choice])
  await panel.getByRole("button", { name: "全部", exact: true }).click()
  const entry = panel.locator(".excerpt").filter({ hasText: action }).filter({ hasText: "Claude" })
  const scroll = () => page.locator(".history").evaluate((el) => el.scrollTop)
  await expect.poll(scroll).toBeGreaterThan(0)
  const before = await scroll()
  await entry.click()
  await expect(marks.first()).toBeInViewport()
  await expect(entry).toHaveAttribute("aria-current", "true")
  await page.screenshot({ path: testInfo.outputPath("reading-1440.png"), animations: "disabled" })
  await page.getByRole("button", { name: "返回原处" }).click()
  await expect.poll(scroll).toBe(before)
  await entry.click()
  await marks.evaluateAll((pieces) => {
    const start = pieces.at(0)
    const end = pieces.at(-1)
    if (!start || !end) throw new Error("Missing highlighted text")
    const range = document.createRange()
    range.setStartBefore(start)
    range.setEndAfter(end)
    const selection = window.getSelection()
    selection?.removeAllRanges()
    selection?.addRange(range)
  })
  await first.getByRole("button", { name: "引用", exact: true }).click()
  await expect(page.getByRole("textbox", { name: "上下文内容" })).toHaveValue(`引用 Claude 的回复\n${action}`)
  await page.getByRole("button", { name: "取消" }).click()
  await page.setViewportSize({ width: 375, height: 812 })
  await page.emulateMedia({ reducedMotion: "reduce" })
  await page.getByRole("button", { name: "滚动到最新消息" }).click()
  await expect(page.getByRole("heading", { name: "Codex 综合" })).toBeInViewport()
  const toggle = page.getByRole("button", { name: "重点摘录" })
  await expect(marks.first()).toBeAttached()
  await expect(panel).toHaveCount(0)
  await toggle.click()
  await expect(page.getByRole("dialog", { name: "重点摘录" })).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath("reading-375.png") })
  await page.keyboard.press("Escape")
  await expect(panel).toHaveCount(0)
  await toggle.click()
  await entry.click()
  await expect(panel).toHaveCount(0)
  await expect(marks.first()).toBeInViewport()
  await expect(input).toBeInViewport()
  await expect(page.getByRole("heading", { name: "Codex 综合" })).toHaveCount(1)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})
test("New replies do not pull the reader away from a highlighted source or the return position", async ({
  page,
}, testInfo) => {
  await page.goto("/#topic/new")
  const question = `**如果断网超过 5 秒，上传会暂停，已经选好的照片会留在原处。**\n\n${"说明材料。".repeat(75)}`
  await page.getByRole("textbox", { name: "讨论消息" }).fill(question)
  await page.getByRole("button", { name: "发起讨论" }).click()
  const summary = page.getByRole("heading", { name: "Codex 综合" })
  await expect(summary).toBeInViewport({ timeout: 15000 })
  const remote = await page.context().newPage()
  const issues = errors.get(page)
  if (issues) watch(remote, issues)
  await remote.goto(page.url())
  await expect(remote.getByRole("heading", { name: "Codex 综合" })).toBeInViewport()
  await page.evaluate(() => document.fonts.ready)
  const original = await summary.boundingBox()
  if (!original) throw new Error("Summary has no position")
  await remote.locator(".excerpt").first().click()
  await page.locator(".excerpt").first().click()
  const position = () => page.locator(".history").evaluate((el) => el.scrollTop)
  await expect(page.locator(".reading-nav")).toBeVisible()
  const reading = await position()
  await remote.getByRole("button", { name: "全体助手", exact: true }).click()
  await remote.getByRole("textbox", { name: "讨论消息" }).fill("还有哪些限制？")
  await remote.getByRole("button", { name: "邀请全体" }).click()
  await expect(page.locator(".reading-nav")).toContainText("2 条新回复", { timeout: 10000 })
  await expect.poll(position).toBe(reading)
  await remote.getByRole("button", { name: "2 条新回复" }).click()
  await expect(remote.locator(".reading-nav")).toHaveCount(0)
  const incoming = remote.getByRole("article").filter({ hasText: "还有哪些限制？" })
  await expect(incoming).toHaveCount(2)
  await expect(incoming.first().locator(".answer-head")).toBeInViewport()
  await page.screenshot({ path: testInfo.outputPath("new-replies.png") })
  await page.getByRole("button", { name: "返回原处" }).click()
  await expect(summary).toBeInViewport()
  // Scroll offsets round to device pixels, but layout boxes use fractional CSS pixels.
  await expect
    .poll(async () => Math.abs(((await summary.boundingBox())?.y ?? Infinity) - original.y))
    .toBeLessThanOrEqual(1)
  await page.getByRole("button", { name: "滚动到最新消息" }).click()
  await expect(page.locator(".discussion-event").last()).toBeInViewport()
  await expect(summary).toHaveCount(1)
})
