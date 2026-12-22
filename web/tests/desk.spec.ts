import { execFileSync } from "node:child_process"
import { randomUUID } from "node:crypto"
import { resolve } from "node:path"
import { expect, type Page, test } from "@playwright/test"

import { isSession, isTopic } from "../src/validate.cjs"

const origin = "11111111-1111-4111-8111-111111111111"
const errors = new WeakMap<Page, string[]>()

function runSkill(thread: string, args: string[], input = ""): unknown {
  const skill = resolve("../skills/acp-flume/scripts/flume")
  const result = execFileSync(skill, ["--port", "21728", ...args], {
    input,
    cwd: "../tests",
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

const editor = (page: Page) => page.getByRole("textbox", { name: "消息输入框" })
const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true })
const hit = (page: Page, name: string) => button(page, name).click()
const synthesis = (page: Page) => page.getByRole("heading", { name: "Codex 综合", exact: true })
async function start(page: Page, url = "/") {
  await page.goto(url)
  await expect(page.getByRole("heading", { name: "想解决什么问题？" })).toBeVisible()
  await expect(button(page, "发送")).toBeDisabled()
  await expect(page.locator(".people button[aria-pressed=true]")).toHaveCount(2)
}
async function single(page: Page) {
  await start(page)
  await hit(page, "Antigravity")
  await expect(button(page, "Claude")).toHaveAttribute("aria-pressed", "true")
}
async function ask(page: Page, value: string) {
  await editor(page).fill(value)
  await hit(page, "发送")
}
async function more(page: Page, action: string) {
  await hit(page, "更多操作")
  await hit(page, action)
}
async function named(page: Page, who: string) {
  await page.locator(".recipient").click()
  await hit(page, who)
  await expect(button(page, `接收人 · ${who}`)).toBeVisible()
}
async function recent(page: Page, value: string) {
  await hit(page, "搜索会话")
  await page.getByRole("searchbox", { name: "搜索会话" }).fill(value)
  await page.locator(".history-list button").first().click()
  await expect(page.locator(".reader")).toBeVisible()
}
async function title(page: Page, value: string) {
  await more(page, "设置讨论标题")
  await page.getByRole("textbox", { name: "讨论标题" }).fill(value)
}
async function again(page: Page) {
  const reopened = await page.context().newPage()
  const issues = errors.get(page)
  if (issues) watch(reopened, issues)
  await reopened.goto(page.url())
  await expect(editor(reopened)).toBeVisible()
  return reopened
}
async function responseMenu(page: Page, n = 0) {
  const article = page.locator("article.answer").nth(n)
  await article.hover()
  await article.getByRole("button", { name: /回复操作$/ }).click()
  return page.locator(".action-menu:popover-open")
}
async function changeLevel(page: Page, name: string, label: string) {
  await hit(page, `${name} 默认强度`)
  const panel = page.getByRole("dialog", { name: "助手强度" })
  const choice = panel.locator(".level-choice").filter({ hasText: label })
  await choice.click()
  await expect(choice).toHaveAttribute("aria-pressed", "true")
  await expect(panel.locator(".level-note").getByRole("status")).toContainText("已保存。下次调用生效")
  await page.keyboard.press("Escape")
}

async function fits(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await expect(button(page, "发送")).toBeInViewport({ ratio: 1 })
  await expect(editor(page)).toBeInViewport({ ratio: 1 })
}

test("Select context, open a session, carry memory and return to an existing or new Codex chat", async ({
  page,
}, testInfo) => {
  await start(page)
  await hit(page, "Claude")
  await expect(button(page, "Antigravity")).toHaveAttribute("aria-pressed", "true")
  await more(page, "补充上下文")
  await page.getByRole("textbox", { name: "上下文内容" }).fill("只分析上传失败的反馈")
  await hit(page, "保存")
  const field = editor(page)
  await field.fill("给出两个方案")
  await field.press("Shift+Enter")
  await expect(field).toHaveValue("给出两个方案\n")
  await field.press("Enter")
  await expect(page.locator(".prose")).toContainText("只分析上传失败的反馈")
  await expect(page.locator(".prose")).not.toContainText("private reasoning")
  await page.locator(".context summary").click()
  await expect(page.locator(".context blockquote")).toHaveText("只分析上传失败的反馈")
  await expect(page.locator(".question").first()).not.toContainText("private reasoning")
  const url = page.url()
  const reopened = await again(page)
  await expect(reopened.locator(".prose")).toHaveCount(1)
  await ask(reopened, "recall")
  await expect(page.locator(".prose")).toHaveCount(2)
  await expect(page.locator(".prose").last()).toContainText("给出两个方案")
  await expect(page).toHaveURL(url)
  await page.locator("article.answer").last().hover()
  await button(page, "回传").last().click()
  await expect(button(page, "确认回传")).toBeDisabled()
  await expect(page.getByRole("button", { name: /发起会话/ })).toBeVisible()
  await page.getByRole("searchbox", { name: "搜索已有 Codex 聊天" }).fill("交互")
  await page.getByRole("button", { name: /交互方案讨论/ }).click()
  await hit(page, "确认回传")
  await expect(page.locator(".receipt")).toContainText("已排队")
  await expect(page.locator(".receipt a")).toHaveAttribute(
    "href",
    "codex://threads/22222222-2222-4222-8222-222222222222",
  )
  await page.locator("article.answer").last().hover()
  await button(page, "回传").last().click()
  await expect(page.getByRole("button", { name: /交互方案讨论/ })).toBeDisabled()
  await page.getByRole("button", { name: /新建 Codex 聊天/ }).click()
  await hit(page, "确认回传")
  await expect(page.locator(".receipt").last()).toContainText("已发送")
  await page.screenshot({ path: testInfo.outputPath("handoff.png") })
  await hit(page, "新会话")
  await expect(editor(page)).toBeEmpty()
  await page.keyboard.press("Control+k")
  await page.getByRole("searchbox", { name: "搜索会话" }).fill("没有这个会话")
  await expect(page.getByText("没找到匹配的会话")).toBeVisible()
  await hit(page, "清空搜索")
  await page.locator(".history-list button").filter({ hasText: "给出两个方案" }).click()
  await expect(page.locator(".receipt")).toHaveCount(2)
})

test("Codex task to Web and back, including changing the return destination and leaving mid-request", async ({
  page,
}, testInfo) => {
  await start(page)
  runSkill(origin, ["ask", "claude", "--title", "跨聊天联动"], "对比这两种方法\n仅带必要背景")
  await recent(page, "跨聊天联动")
  await expect(page.getByText("发起聊天已接收")).toBeVisible()
  await expect(page.getByText("来自 Codex · 项目任务")).toBeVisible()
  await expect(page.getByPlaceholder(/在临时目录中追问/)).toBeVisible()
  await expect(page.getByRole("link", { name: "打开发起聊天" })).toHaveAttribute(
    "href",
    `codex://threads/${origin}`,
  )
  await expect(page.getByText("回传至 发起聊天")).toBeVisible()
  await ask(page, "recall")
  await expect(page.locator(".prose").last()).toContainText("仅带必要背景")
  await expect(page.locator(".receipt").last()).toContainText("已排队")
  await more(page, "回传位置，发起聊天")
  await page.getByRole("button", { name: /交互方案讨论/ }).click()
  await page.screenshot({ path: testInfo.outputPath("routes.png") })
  await hit(page, "确认")
  await ask(page, "换一个角度")
  await hit(page, "新会话")
  await expect(page.getByRole("heading", { name: "想解决什么问题？" })).toBeVisible()
  await recent(page, "跨聊天联动")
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
  await more(page, "会话详情")
  await expect(page.getByRole("dialog")).toContainText(origin)
  await page.keyboard.press("Escape")
  await expect(page.getByRole("dialog")).toHaveCount(0)
})

test("Cancellation removes preview text and failed turns are recoverable", async ({ page }) => {
  await single(page)
  await ask(page, "sleep")
  await expect(page.locator(".preview")).toHaveText("working")
  await hit(page, "停止回复")
  await expect(page.getByText("已停止回复")).toBeVisible()
  await expect(page.locator(".preview")).toHaveCount(0)
  await ask(page, "partial")
  await expect(page.getByText(/未收到完整回复/)).toBeVisible()
  await expect(button(page, "回传")).toHaveCount(0)
  await ask(page, "重新开始")
  await expect(page.locator(".prose")).toContainText("重新开始")
  await expect(page.locator(".prose")).not.toContainText("partial")
})

test("Only an explicit authentication failure asks the user to check login", async ({ page }) => {
  await single(page)
  for (const [prompt, reason] of [
    ["network-error", "网络连接失败"],
    ["permission-cancel", "未获得操作权限"],
    ["exit", "连接已中断"],
    ["auth-required", "身份验证"],
  ] as const) {
    await ask(page, prompt)
    const failure = page.locator(".interrupted").last()
    await expect(failure).toContainText(reason)
    if (prompt === "auth-required") await expect(failure).toContainText("登录")
    else await expect(failure).not.toContainText("登录")
    await expect(failure).not.toContainText("sensitive diagnostic")
  }
  await ask(page, "recover")
  await expect(page.locator(".prose").last()).toContainText("recover")
})

test("Mobile composer, keyboard, history and dialogs fit small screens", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 375, height: 812 })
  await page.emulateMedia({ reducedMotion: "reduce" })
  await start(page)
  await fits(page)
  await page.screenshot({ path: testInfo.outputPath("mobile.png") })
  await hit(page, "搜索会话")
  await expect(page.getByRole("dialog")).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(page.getByRole("dialog")).toHaveCount(0)
  await hit(page, "Claude")
  await ask(page, "手机端问题")
  await expect(page.locator(".prose")).toContainText("手机端问题")
  await page.setViewportSize({ width: 812, height: 375 })
  await fits(page)
  await more(page, "补充上下文")
  await page.getByRole("textbox", { name: "上下文内容" }).fill("横屏")
  await hit(page, "保存")
  await expect(page.locator(".context-edit")).toHaveText("横屏")
})

test("A missing queue acknowledgement keeps the answer and allows a different destination", async ({
  page,
}) => {
  await start(page, "/#workspace")
  await hit(page, "Antigravity")
  await more(page, "回传位置，仅在 Web")
  await page.getByRole("button", { name: /异常队列/ }).click()
  await hit(page, "确认")
  await ask(page, "保留这条回复")
  await expect(page.locator(".receipt")).toContainText("回传待核对")
  await expect(page.locator(".receipt a")).toHaveAttribute(
    "href",
    "codex://threads/44444444-4444-4444-8444-444444444444",
  )
  await expect(page.locator(".prose")).toContainText("保留这条回复")
  await button(page, "回传").focus()
  await expect(button(page, "回传")).toBeFocused()
  await page.keyboard.press("Enter")
  await expect(page.getByRole("dialog").getByRole("button", { name: /异常队列/ })).toBeDisabled()
  await page.getByRole("button", { name: /新建 Codex 聊天/ }).click()
  await hit(page, "确认回传")
  await expect(page.locator(".receipt").last()).toContainText("已发送")
  await expect(page.locator(".prose")).toHaveCount(1)
  await button(page, "回传").focus()
  await expect(button(page, "回传")).toBeFocused()
  await page.keyboard.press("Enter")
  await expect(page.getByRole("button", { name: /新建 Codex 聊天/ })).toBeDisabled()
  await page.keyboard.press("Escape")
})

test("Background requests made from outside the project return to the originating chat once", async ({
  page,
}) => {
  await start(page)
  const request = randomUUID()
  const args = ["ask", "agy", "--background", "--title", "后台评审", "--request-id", request]
  const enqueued = runSkill(origin, args, "仅评审方案")
  expect(runSkill(origin, args, "仅评审方案")).toEqual(enqueued)
  await recent(page, "后台评审")
  await expect(page.locator(".receipt")).toContainText("已排队 · 发起会话")
  await expect(page.locator(".prose")).toHaveCount(1)
  expect(enqueued).toEqual({
    url: page.url(),
    session_id: new URL(page.url()).hash.slice(1),
    turn_id: request,
  })
})

test("The bound desktop chat receives both originals once and stops spinning after synthesis", async ({
  page,
}, testInfo) => {
  await start(page, "/#topic/new")
  await title(page, "桌面保持打开")
  await ask(page, "live discussion")
  const progress = page.locator(".progress-note")
  await expect(progress).toContainText("收集中")
  await expect(progress.locator(".spinner")).toHaveCount(1)
  await expect(synthesis(page)).toHaveCount(1, { timeout: 15000 })
  await expect(page.locator(".voices .answer .prose")).toHaveCount(2)
  await expect(page.locator(".action-note").filter({ hasText: "已随消息送达 Codex" })).toHaveCount(2)
  await expect(page.locator(".sync-wait,.progress-note")).toHaveCount(0)
  await expect(page.getByText(/以下是本轮尚未送达/)).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath("open-desktop.png") })
  await hit(page, "搜索会话")
  const row = page.locator(".history-list button").filter({ hasText: "桌面保持打开" })
  await expect(row).toHaveAttribute("title", /已综合/)
  await expect(row.locator(".spinner")).toHaveCount(0)
  await page.keyboard.press("Escape")
  const reopened = await again(page)
  await expect(synthesis(reopened)).toHaveCount(1)
  await expect(reopened.locator(".action-note").filter({ hasText: "已随消息送达 Codex" })).toHaveCount(2)
})

test("Live review, interjection, quote, reading evidence and revision stay on the same thread", async ({
  page,
}, testInfo) => {
  test.setTimeout(50000)
  await start(page)
  await title(page, "实时讨论验证")
  const input = editor(page)
  await input.fill("live discussion")
  await page.screenshot({ path: testInfo.outputPath("start.png") })
  await hit(page, "发送")
  await expect(page).toHaveURL(/#topic\/[0-9a-f-]+$/)
  const chat = page.getByRole("link", { name: "打开 Codex" })
  await expect(chat).toHaveAttribute("href", /^codex:\/\/threads\//)
  const id = await chat.getAttribute("href")
  await expect(page.getByText("正在整理意见", { exact: true }).first()).toBeVisible()
  await expect(button(page, "接收人 · 仅发布")).toHaveAttribute("title", "全员可见，无人需要回答")
  await named(page, "Codex")
  await ask(page, "有没有遗漏？")
  const reopened = await again(page)
  await expect(reopened.getByText("有没有遗漏？", { exact: true })).toBeVisible()
  await expect(synthesis(page)).toHaveCount(1, { timeout: 15000 })
  await expect(synthesis(reopened)).toBeInViewport()
  await expect(page.locator(".action-note").filter({ hasText: "已写入 Codex 上下文" })).toHaveCount(2)
  await expect(page.locator(".prose").filter({ hasText: "有没有遗漏" })).toHaveCount(1)
  await input.fill("@unknown 看看引用")
  await expect(button(page, "发送")).toBeDisabled()
  await named(page, "Claude")
  await expect(input).toHaveValue("看看引用")
  await named(page, "仅发布")
  await input.fill("我的草稿")
  const claude = page
    .getByRole("article")
    .filter({ has: page.getByRole("heading", { name: "Claude", exact: true }) })
  await claude.hover()
  await hit(page, "请 Antigravity 回应")
  await expect(button(page, "接收人 · Antigravity")).toBeVisible()
  await expect(input).toHaveValue("我的草稿")
  await hit(page, "取消引用")
  await expect(input).toHaveValue("我的草稿")
  await expect(button(page, "接收人 · 仅发布")).toBeVisible()
  await input.fill("")
  async function selectExcerpt() {
    await claude.locator(".prose p").first().click()
    await claude
      .locator(".prose p")
      .first()
      .evaluate((p) => {
        const text = p.firstChild
        if (!text?.textContent) throw Error("Missing Claude text")
        const start = text.textContent.indexOf("live discussion")
        window.getSelection()?.setBaseAndExtent(text, start, text, start + "live discussion".length)
      })
    await claude.hover()
    expect(await page.evaluate(() => window.getSelection()?.toString())).toBe("live discussion")
  }
  await selectExcerpt()
  const quotes = await responseMenu(page)
  await quotes.getByRole("button", { name: "引用原话" }).click()
  await expect(page.locator(".context-edit")).toHaveText("Claude · live discussion")
  await expect(button(page, "接收人 · 仅发布")).toBeVisible()
  await hit(page, "取消引用")
  await selectExcerpt()
  await hit(page, "请 Antigravity 回应")
  await expect(input).toHaveValue("你怎么看这条意见？")
  await hit(page, "编辑上下文")
  await expect(page.getByRole("textbox", { name: "上下文内容" })).toHaveValue(
    "引用 Claude 的回复\nlive discussion",
  )
  await hit(page, "取消")
  await expect(page.locator(".context-edit")).toHaveText("Claude · live discussion")
  await input.fill("@agy 看看引用")
  await expect(input).toHaveValue("看看引用")
  await hit(page, "发送")
  await expect(reopened.locator(".action-note").filter({ hasText: "已写入 Codex 上下文" })).toHaveCount(3, {
    timeout: 10000,
  })
  await expect(synthesis(page)).toHaveCount(1)
  // Selecting the excerpt scrolled the reader up, so new replies do not move it.
  await hit(page, "滚动到最新消息")
  await expect(page.locator(".voices .answer").last()).toBeInViewport()
  const menu = await responseMenu(page, -1)
  await menu.getByRole("button", { name: /回答依据/ }).click()
  const evidence = page.getByRole("dialog")
  await expect(evidence.getByRole("heading", { name: "本次回答依据" })).toBeVisible()
  await expect(evidence.getByText("Codex 综合", { exact: true })).toBeVisible()
  await expect(evidence.getByText("Claude", { exact: true })).toBeVisible()
  await page.keyboard.press("Escape")
  await page.screenshot({ path: testInfo.outputPath("discussion.png"), animations: "disabled" })
  await page.setViewportSize({ width: 375, height: 812 })
  await expect(chat).toBeVisible()
  await named(page, "新一轮")
  await input.fill("修改目标")
  await page.screenshot({ path: testInfo.outputPath("discussion-mobile.png"), animations: "disabled" })
  await hit(page, "发送")
  await expect(synthesis(reopened)).toHaveCount(2, { timeout: 15000 })
  await expect(synthesis(page)).toHaveCount(2)
  await hit(page, "总结")
  const rounds = page.getByRole("combobox", { name: "总结轮次" })
  await expect(rounds.locator("option:checked")).toHaveText("第 2 轮 · 最新")
  await rounds.selectOption({ label: "第 1 轮" })
  await hit(page, "在讨论中查看")
  await expect(synthesis(page).first()).toBeInViewport()
  await hit(page, "回到总结")
  await expect(rounds.locator("option:checked")).toHaveText("第 1 轮")
  await hit(page, "讨论")
  await expect(chat).toHaveAttribute("href", id ?? "")
  await fits(page)
})

test("Start and continue the same discussion via the Codex skill", async ({ page }) => {
  await start(page)
  const request = randomUUID()
  runSkill(
    origin,
    ["discuss", "claude", "agy", "--title", "来自技能的讨论", "--request-id", request],
    "讨论任务\n必要背景",
  )
  await recent(page, "来自技能的讨论")
  await expect(page.getByText("Codex · 项目任务 · 点名 全体助手")).toBeVisible()
  await expect(synthesis(page)).toHaveCount(1, { timeout: 10000 })
  const chat = await page.getByRole("link", { name: "打开 Codex" }).getAttribute("href")
  if (!chat) throw Error("missing Codex link")
  runSkill(chat.split("/").at(-1) ?? "", ["post", "--to", "claude"], "指定追问")
  await expect(page.getByText("指定追问", { exact: true })).toBeVisible()
  await expect(page.locator(".action-note").filter({ hasText: "已写入 Codex 上下文" })).toHaveCount(3, {
    timeout: 10000,
  })
  await expect(synthesis(page)).toHaveCount(1)
  await expect(page).toHaveURL(`/#topic/${request}`)
})

test("Public posts stay quiet while delegated reviews are paused, including in a new tab", async ({
  page,
}) => {
  test.setTimeout(45000)
  await start(page, "/#topic/new")
  await more(page, "Codex 主持两轮互评")
  await ask(page, "live discussion")
  await hit(page, "暂停主持")
  await expect(page.locator(".progress-note")).toContainText("主持已暂停")
  await expect(page.locator(".progress-note .spinner")).toHaveCount(0)
  const viewer = await again(page)
  await expect(viewer.locator(".progress-note")).toContainText("主持已暂停")
  await expect(viewer.locator(".progress-note .spinner")).toHaveCount(0)
  await expect(page.locator(".action-note").filter({ hasText: "已写入 Codex 上下文" })).toHaveCount(2)
  await editor(page).fill("只确认清单，正文引用 @agy")
  await more(page, "更新共同要求")
  await hit(page, "发送")
  await expect(page.getByText("仅发布 · 更新共同要求")).toBeVisible()
  await expect(page.getByText("依据此前的共同要求，后续已更新")).toHaveCount(2)
  await expect(page.getByRole("article")).toHaveCount(2)
  await hit(viewer, "继续主持")
  await expect(synthesis(page)).toHaveCount(1, { timeout: 30000 })
  await expect(page.getByRole("heading", { name: "Codex 主持", exact: true })).toHaveCount(2)
  await expect(page.locator(".action-note").filter({ hasText: "已写入 Codex 上下文" })).toHaveCount(6)
  await page.setViewportSize({ width: 375, height: 568 })
  const menu = await responseMenu(page, -2)
  await menu.getByRole("button", { name: /回答依据/ }).click()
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
  await expect(button(page, "接收人 · 仅发布")).toBeVisible()
})

test("Inline findings verify exact sources and surface a later Codex answer on desktop and mobile", async ({
  page,
}, testInfo) => {
  await start(page, "/#topic/new")
  const long = `请给出 claude 的独立意见，说明断网时草稿怎样保存。\n\n${"说明材料。".repeat(60)}`
  await ask(page, long)
  await expect(synthesis(page)).toHaveCount(1, { timeout: 15000 })
  const points = page.getByRole("region", { name: "结论要点" })
  const findings = points.locator(".claim")
  await expect(findings).toHaveCount(2)
  await expect(findings.first().locator("b")).toHaveText("结论")
  await expect(points).not.toContainText("已核实")
  await expect(findings.nth(1).locator("b")).toHaveText("有分歧")
  await expect(points.locator(".unmatched")).toHaveCount(1)
  await expect(points.locator(".unmatched small")).toHaveText("未找到对应原话")
  await expect(points.locator(".unmatched q")).toHaveText("这句话不在任何原文里")
  await expect(points.locator(".reference").first()).toContainText("claude 的独立意见")
  await expect(page.locator(".brief-stale")).toHaveCount(0)
  const claude = page
    .getByRole("article")
    .filter({ has: page.getByRole("heading", { name: "Claude", exact: true }) })
  const agy = page
    .getByRole("article")
    .filter({ has: page.getByRole("heading", { name: "Antigravity", exact: true }) })
  const scroll = () => page.locator(".reader").evaluate((el) => el.scrollTop)
  await expect.poll(scroll).toBeGreaterThan(0)
  const before = await scroll()
  const citation = button(page, "查看 Claude 的原话 1")
  const toggle = button(page, "标出引文")
  const cited = claude.locator("mark[data-quote]")
  await expect(toggle).toHaveAttribute("aria-pressed", "true")
  await expect(toggle.locator(".switch-track")).toBeVisible()
  await expect(cited).toHaveText("claude 的独立意见")
  const passiveColor = await cited.evaluate((el) => getComputedStyle(el).backgroundColor)
  await toggle.click()
  await expect(toggle).toHaveAttribute("aria-pressed", "false")
  await expect(cited).toHaveCount(0)
  await expect.poll(scroll).toBe(before)
  await citation.click()
  await expect(cited).toHaveText("claude 的独立意见")
  await expect(cited).toHaveAttribute("data-focused", "true")
  await expect(cited).not.toHaveCSS("background-color", passiveColor)
  await expect(agy.locator(".prose mark")).toHaveCount(0)
  await expect(page.locator(".question mark")).toHaveCount(0)
  await expect(cited).toBeInViewport()
  await expect(citation).toHaveAttribute("aria-pressed", "true")
  await page.screenshot({ path: testInfo.outputPath("findings-1440.png"), animations: "disabled" })
  await hit(page, "回到结论")
  await expect.poll(scroll).toBe(before)
  await expect(cited).toHaveCount(0)
  await named(page, "Codex")
  await ask(page, "核心思路需要改吗？")
  const stale = page.locator(".brief-stale")
  await expect(stale).toContainText("结论可能已经改变", { timeout: 10000 })
  await hit(page, "总结")
  await page.getByRole("region", { name: "讨论总结" }).locator(".brief-stale").click()
  await expect(page.locator(".answer").last()).toBeInViewport()
  await hit(page, "回到总结")
  await hit(page, "讨论")
  await stale.click()
  await expect(page.locator(".answer").last()).toBeInViewport()
  await hit(page, "回到结论")
  await page.setViewportSize({ width: 375, height: 812 })
  await page.emulateMedia({ reducedMotion: "reduce" })
  await citation.click()
  await expect(cited).toBeInViewport()
  await page.screenshot({ path: testInfo.outputPath("findings-375.png") })
  await page.keyboard.press("Escape")
  await expect(cited).toHaveCount(0)
  await fits(page)
})

test("A plain session has no findings and no automatic highlights", async ({ page }) => {
  await single(page)
  await ask(page, "**风险**：如果文件超过 5 MB，上传会失败，原文件不会丢失。")
  await expect(page.locator(".prose strong")).toHaveText("风险")
  await expect(button(page, "标出引文")).toHaveCount(0)
  await expect(page.locator("mark,.points,.recipient")).toHaveCount(0)
})

test("New replies do not move the highlighted source or the return position", async ({ page }, testInfo) => {
  await start(page, "/#topic/new")
  await ask(page, `请给出 claude 的独立意见。\n\n${"说明材料。".repeat(75)}`)
  const summary = synthesis(page)
  await expect(summary).toBeInViewport({ timeout: 15000 })
  const remote = await again(page)
  await expect(synthesis(remote)).toBeInViewport()
  await page.evaluate(() => document.fonts.ready)
  const original = await summary.boundingBox()
  if (!original) throw Error("Summary has no position")
  await hit(remote, "查看 Claude 的原话 1")
  await hit(page, "查看 Claude 的原话 1")
  const position = () => page.locator(".reader").evaluate((el) => el.scrollTop)
  await expect(page.locator(".restore")).toBeVisible()
  const reading = await position()
  await named(remote, "全体助手")
  await ask(remote, "还有哪些限制？")
  await expect(page.locator(".restore")).toContainText("2 条新回复", { timeout: 10000 })
  await expect.poll(position).toBe(reading)
  await hit(remote, "2 条新回复")
  await expect(remote.locator(".restore")).toHaveCount(0)
  const incoming = remote.getByRole("article").filter({ hasText: "还有哪些限制？" })
  await expect(incoming).toHaveCount(2)
  await expect(incoming.first().locator(".byline")).toBeInViewport()
  await page.screenshot({ path: testInfo.outputPath("new-replies.png") })
  await hit(page, "回到结论")
  await expect(summary).toBeInViewport()
  await expect
    .poll(async () => Math.abs(((await summary.boundingBox())?.y ?? Infinity) - original.y))
    .toBeLessThanOrEqual(1)
  await hit(page, "滚动到最新消息")
  await expect(page.locator(".answer").last()).toBeInViewport()
  await expect(summary).toHaveCount(1)
})

test("One composer explains individual replies, comparison and optional review before sending", async ({
  page,
}, testInfo) => {
  const writes: string[] = []
  page.on("request", (request) => {
    if (request.method() === "POST") writes.push(request.url())
  })
  await start(page)
  const caption = page.locator(".start-options")
  const review = page.getByRole("checkbox", { name: "Codex 主持两轮互评" })
  await expect(page.locator(".start-guide")).toContainText("对照观点和依据")
  await expect(caption).toContainText("2 位分别回答，Codex 总结")
  await expect(review).not.toBeChecked()
  await expect(editor(page)).toHaveAttribute("placeholder", "写下问题、任务或方案…")
  await editor(page).fill("比较这两种方案的风险")
  await review.check()
  await expect(caption).toContainText("Codex 主持互评后总结")
  await more(page, "Codex 主持两轮互评")
  await expect(review).not.toBeChecked()
  await review.check()
  await hit(page, "Antigravity")
  await expect(review).toHaveCount(0)
  await expect(caption).toContainText("与 Claude 单独对话")
  await hit(page, "回传到 Codex")
  await expect(page.getByRole("dialog", { name: "选择回传位置" })).toBeVisible()
  await expect(page.getByRole("button", { name: /发起会话/ })).toBeVisible()
  await page.keyboard.press("Escape")
  await hit(page, "Antigravity")
  await expect(review).not.toBeChecked()
  await expect(button(page, "回传到 Codex")).toHaveCount(0)
  await hit(page, "只问 Codex")
  await expect(caption).toContainText("与 Codex 单独对话")
  await expect(page.locator(".people button[aria-pressed=true]")).toHaveCount(1)
  await expect(editor(page)).toHaveValue("比较这两种方案的风险")
  await hit(page, "Claude")
  await hit(page, "Antigravity")
  for (const width of [375, 320]) {
    await page.setViewportSize({ width, height: 568 })
    await expect(review).toBeInViewport({ ratio: 1 })
    await expect(page.locator(".people")).toHaveCSS("height", "40px")
    await expect(page.locator(".people button").first()).toHaveCSS("height", "40px")
    await expect(page.locator(".start-options > span")).toBeInViewport({ ratio: 1 })
    await fits(page)
  }
  await page.screenshot({ path: testInfo.outputPath("selection-320.png") })
  expect(writes).toEqual([])
})

test("A new draft, member selection and IME input stay local until confirmed", async ({ page }) => {
  await start(page, "/#new")
  const sidebar = page.getByRole("navigation", { name: "会话导航" })
  await expect(sidebar).toBeVisible()
  await expect(sidebar.getByRole("button", { name: "搜索会话" })).toBeVisible()
  await expect(page.locator("aside,.settings,.profile,.pictures")).toHaveCount(0)
  await expect(page.locator(".app")).not.toContainText(
    /本地预览|字号|用户设置|偏好设置|收藏|项目管理|品牌与图标/,
  )
  const input = editor(page)
  await hit(page, "只问 Codex")
  await expect(page.locator(".people button[aria-pressed=true]")).toHaveCount(1)
  await hit(page, "只问 Codex")
  await input.fill("中文输入法候选词")
  await expect(button(page, "发送")).toBeDisabled()
  await hit(page, "Claude")
  await input.focus()
  await input.dispatchEvent("compositionstart")
  await input.dispatchEvent("keydown", { key: "Enter", code: "Enter", isComposing: true })
  await input.dispatchEvent("compositionend")
  await expect(input).toHaveValue("中文输入法候选词")
  await input.press("End")
  await input.press("Shift+Enter")
  await expect(input).toHaveValue("中文输入法候选词\n")
  await expect(page.locator(".start")).toBeVisible()
  await input.fill("原始资料".repeat(2000))
  await more(page, "补充上下文")
  await page.getByLabel("上下文内容").fill("更多上下文".repeat(1500))
  await expect(button(page, "保存")).toBeDisabled()
  await hit(page, "取消")
  await input.fill("确认后再发送")
  await hit(page, "发送")
  await expect(page.locator(".prose")).toHaveCount(1)
  await input.fill("留给当前会话的草稿")
  await hit(page, "新会话")
  await expect(input).toHaveValue("")
  await input.fill("尚未发送的新讨论")
  await recent(page, "确认后再发送")
  await expect(input).toHaveValue("留给当前会话的草稿")
  await page.goBack()
  await expect(input).toHaveValue("尚未发送的新讨论")
})

test("Full quotes retain Markdown and over-limit replies stay intact for editing", async ({ page }) => {
  await single(page)
  const markdown = "请核对 [变更说明](https://example.org/release) 和 `version`。"
  await ask(page, markdown)
  const menu = await responseMenu(page)
  await menu.getByRole("button", { name: "引用原话" }).click()
  await hit(page, "编辑上下文")
  const context = page.getByRole("textbox", { name: "上下文内容" })
  expect(await context.inputValue()).toContain(markdown)
  await hit(page, "取消")
  await hit(page, "取消引用")
  const long = `${"长段落".repeat(2665)}保留末尾`
  await ask(page, long)
  await expect(page.locator(".prose")).toHaveCount(2)
  const second = await responseMenu(page, 1)
  await second.getByRole("button", { name: "引用原话" }).click()
  await editor(page).fill("核对引文")
  await expect(page.getByRole("alert")).toContainText("引用超过 8,000 字")
  await expect(button(page, "发送")).toBeDisabled()
  await hit(page, "编辑上下文")
  expect(await context.inputValue()).toContain(long)
  await expect(button(page, "保存")).toBeDisabled()
  await context.fill("选取末尾的原话")
  await hit(page, "保存")
  await expect(button(page, "发送")).toBeEnabled()
  await expect(editor(page)).toHaveValue("核对引文")
})

test("A lost response is safely retried against the same request with the draft intact", async ({ page }) => {
  await single(page)
  const attempts: string[] = []
  await page.route("**/api/turns", async (route) => {
    const request = route.request()
    attempts.push(request.postData() ?? "")
    if (attempts.length === 1) {
      const res = await route.fetch()
      expect(res.status()).toBe(202)
      await route.fulfill({ status: 200, json: { code: "fixture", message: "回执未能读取" } })
    } else await route.continue()
  })
  await ask(page, "确认重复提交只保留一轮")
  await expect(page.getByRole("alert")).toContainText("回执未能读取")
  await expect(editor(page)).toHaveValue("确认重复提交只保留一轮")
  await hit(page, "重试")
  await expect(page.locator(".prose")).toHaveCount(1)
  expect(attempts).toHaveLength(2)
  expect(attempts[0]).toBe(attempts[1])
  await hit(page, "搜索会话")
  await expect(
    page.locator(".history-list button").filter({ hasText: "确认重复提交只保留一轮" }),
  ).toHaveCount(1)
})

test("Fetching, malformed responses and an empty agent list recover without reloading", async ({ page }) => {
  const hold = new AbortController()
  let state = "invalid"
  await page.route("**/api/workspace", async (route) => {
    if (!hold.signal.aborted)
      await new Promise<void>((resolve) =>
        hold.signal.addEventListener("abort", () => resolve(), { once: true }),
      )
    if (state === "invalid") return route.fulfill({ json: { missing: "agents" } })
    if (state === "empty") return route.fulfill({ json: { agents: [], sessions: [], topics: [] } })
    await route.continue()
  })
  await page.goto("/")
  await expect(page.getByRole("status", { name: "正在加载会话", exact: true })).toBeVisible()
  hold.abort()
  await expect(page.getByText("暂时无法打开会话")).toBeVisible()
  await expect(page.getByRole("alert")).toContainText("服务响应格式异常")
  state = "empty"
  await hit(page, "重试")
  await expect(page.getByText("暂无可用助手")).toBeVisible()
  state = "live"
  await hit(page, "重新检查")
  await expect(editor(page)).toBeVisible()
})

test("Batch archive and restore keep both chat types, links and drafts", async ({ page }, testInfo) => {
  test.setTimeout(45000)
  const tag = randomUUID().slice(0, 8)
  const solo = `调研访谈 ${tag}`
  const group = `整理调研结论 ${tag}`
  await single(page)
  await ask(page, solo)
  await expect(page.locator(".prose")).toContainText(solo)
  const link = page.url()
  await editor(page).fill("保留这段草稿")
  await hit(page, "新会话")
  await ask(page, group)
  await expect(synthesis(page)).toBeVisible({ timeout: 15000 })
  const discussion = page.url()
  const other = await again(page)
  const recents = page.locator(".recents .session-row").filter({ hasText: tag })
  const search = page.getByRole("searchbox", { name: "搜索会话" })
  const rows = page.locator(".history-list .session-row")

  await hit(page, "管理会话")
  await expect(button(page, "归档")).toBeDisabled()
  await search.fill(solo)
  await rows.first().click()
  await expect(button(page, "归档 1 项")).toBeEnabled()
  await search.fill(tag)
  await expect(button(page, "归档")).toBeDisabled()
  await page.getByRole("checkbox", { name: "全选匹配项" }).check()
  await expect(rows.locator("input:checked")).toHaveCount(2)
  await page.screenshot({ path: testInfo.outputPath("archive-1440.png"), animations: "disabled" })
  await page.route(
    "**/api/archive",
    (route) => route.fulfill({ json: { code: "test", message: "保存失败" } }),
    {
      times: 1,
    },
  )
  await hit(page, "归档 2 项")
  await expect(page.getByRole("alert")).toContainText("保存失败")
  await expect(rows.locator("input:checked")).toHaveCount(2)
  await expect(recents).toHaveCount(2)
  await hit(page, "归档 2 项")
  await expect(page).toHaveURL(/#new$/)
  await expect(recents).toHaveCount(0)
  await expect(other.locator(".recents .session-row").filter({ hasText: tag })).toHaveCount(0)
  await expect(other).toHaveURL(discussion)
  await expect(synthesis(other)).toBeVisible()

  await hit(page, "搜索会话")
  await search.fill(tag)
  await expect(page.getByText("没找到匹配的会话")).toBeVisible()
  await hit(page, "已归档")
  await rows.filter({ hasText: solo }).click()
  await expect(page).toHaveURL(link)
  await expect(editor(page)).toHaveValue("保留这段草稿")
  await page.setViewportSize({ width: 375, height: 812 })
  await hit(page, "会话")
  await hit(page, "已归档")
  await hit(page, "多选")
  await rows.filter({ hasText: solo }).click()
  await expect(page.getByRole("checkbox", { name: "全选" })).toHaveJSProperty("indeterminate", true)
  await rows.filter({ hasText: group }).click()
  await expect(button(page, "恢复 2 项")).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: testInfo.outputPath("restore-375.png"), animations: "disabled" })
  await hit(page, "恢复 2 项")
  await expect(page.getByRole("dialog")).toHaveCount(0)
  await expect(page).toHaveURL(link)
  await hit(page, "新会话")
  await expect(recents).toHaveCount(2)
  await recents.filter({ hasText: group }).click()
  await expect(page).toHaveURL(discussion)
  await expect(synthesis(page)).toBeVisible()
})

test("A failed archive refresh hides stale rows and shows progress on retry", async ({ page }) => {
  await single(page)
  const label = `检查归档缓存 ${randomUUID().slice(0, 8)}`
  await ask(page, label)
  await expect(page.locator(".prose")).toContainText(label)
  const request = {
    headers: { "X-Flume-Client": "1" },
    data: { archived: true, items: [{ kind: "session", id: new URL(page.url()).hash.slice(1) }] },
  }
  expect((await page.request.post("/api/archive", request)).ok()).toBe(true)
  await hit(page, "管理会话")
  await hit(page, "已归档")
  const row = page.locator(".pick-row").filter({ hasText: label })
  await row.click()
  await expect(button(page, "恢复 1 项")).toBeEnabled()

  let fail = true
  let resume: (() => void) | undefined
  const paused = new Promise<void>((resolve) => {
    resume = resolve
  })
  await page.route("**/api/archive", async (route) => {
    if (fail) return route.fulfill({ json: { code: "test", message: "读取归档失败" } })
    await paused
    await route.continue()
  })
  // A change in a second client triggers a background refresh through the event stream.
  expect((await page.request.post("/api/archive", request)).ok()).toBe(true)
  await expect(page.getByRole("alert")).toContainText("读取归档失败")
  await expect(row).toHaveCount(0)
  await expect(button(page, "恢复")).toBeDisabled()
  fail = false
  await hit(page, "重试")
  try {
    await expect(page.getByText("正在加载归档")).toBeVisible()
    await expect(button(page, "重试")).toHaveCount(0)
  } finally {
    resume?.()
  }
  await expect(row).toBeVisible()
  await hit(page, "恢复 1 项")
  await expect(page.getByRole("dialog")).toHaveCount(0)
  await expect(page.locator(".recents")).toContainText(label)
})

test("Home exposes both histories, direct switching keeps drafts, and search accepts session IDs", async ({
  page,
}, testInfo) => {
  test.setTimeout(45000)
  await single(page)
  const individual = "断网时如何保存草稿"
  const group = "比较两种草稿同步方案"
  await ask(page, individual)
  await expect(page.locator(".prose")).toContainText(individual)
  const url = page.url()
  await editor(page).fill("只留在这条单人会话")
  await hit(page, "新会话")
  await expect(page.locator(".people button[aria-pressed=true]")).toHaveCount(2)
  await ask(page, group)
  await expect(synthesis(page)).toBeVisible({ timeout: 15000 })
  const topicUrl = page.url()
  await hit(page, "新会话")
  const nav = page.getByRole("navigation", { name: "会话导航" })
  const recent = nav.getByRole("region", { name: "最近会话" })
  const session = recent.getByRole("button").filter({ hasText: individual })
  const topic = recent.getByRole("button").filter({ hasText: group })
  await expect(recent.locator(".session-row").first()).toContainText(group)
  await expect(recent.locator(".session-row").nth(1)).toContainText(individual)
  await expect(session).toBeInViewport({ ratio: 1 })
  await expect(topic).toBeInViewport({ ratio: 1 })
  await expect(page.getByRole("dialog")).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath("home-1440.png") })
  await session.click()
  await expect(page).toHaveURL(url)
  await expect(editor(page)).toHaveValue("只留在这条单人会话")
  await expect(session).toHaveAttribute("aria-current", "page")
  await expect(button(page, "总结")).toHaveCount(0)
  await topic.click()
  await expect(page).toHaveURL(topicUrl)
  await expect(topic).toHaveAttribute("aria-current", "page")
  await hit(page, "收起会话列表")
  await expect(session).toHaveCount(0)
  await page.keyboard.press("Control+k")
  const search = page.getByRole("searchbox", { name: "搜索会话" })
  await search.fill(new URL(url).hash.slice(1))
  await expect(page.locator(".history-list button")).toHaveCount(1)
  await search.press("ArrowDown")
  await search.press("Enter")
  await expect(page).toHaveURL(url)
  await hit(page, "展开会话列表")
  await expect(session).toBeInViewport({ ratio: 1 })
  await hit(page, "新会话")
  await page.setViewportSize({ width: 375, height: 812 })
  await expect(session).toBeInViewport({ ratio: 1 })
  await expect(topic).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: testInfo.outputPath("home-375.png") })
  await session.click()
  await expect(editor(page)).toHaveValue("只留在这条单人会话")
  await hit(page, "会话")
  await search.fill(group)
  await search.press("Enter")
  await expect(page).toHaveURL(topicUrl)
  await expect(button(page, "总结")).toBeInViewport()
  await fits(page)
})

test("Summary opens from anywhere, returns from exact sources, and keeps the discussion in place", async ({
  page,
}, testInfo) => {
  await start(page)
  await title(page, "草稿的离线保存和恢复")
  await ask(page, `请给出 claude 的独立意见。\n\n${"测试说明。".repeat(100)}`)
  await expect(synthesis(page)).toBeVisible({ timeout: 15000 })
  const writes: string[] = []
  page.on("request", (r) => {
    if (r.method() === "POST") writes.push(r.url())
  })
  await editor(page).fill("稍后追问")
  const reader = page.locator(".reader")
  const scroll = () => reader.evaluate((el) => el.scrollTop)
  await reader.evaluate((el) => {
    el.scrollTop = 75
  })
  await expect.poll(scroll).toBe(75)
  await expect(synthesis(page)).not.toBeInViewport()
  await hit(page, "总结")
  const summary = page.getByRole("region", { name: "讨论总结" })
  await expect(summary).toBeVisible()
  await expect(summary.locator(".claim")).toHaveCount(2)
  await expect(summary.locator(".prose")).toHaveText("本轮综合完成")
  await expect(editor(page)).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath("summary-1440.png") })
  const source = summary.getByRole("button", { name: "查看 Claude 的原话 1" })
  await source.click()
  const mark = page.locator("mark[data-quote]")
  await expect(mark).toBeInViewport()
  await expect(mark).toHaveText("claude 的独立意见")
  await hit(page, "回到总结")
  await expect(source).toBeFocused()
  await hit(page, "在讨论中查看")
  await expect(synthesis(page)).toBeInViewport()
  await page.keyboard.press("Escape")
  await expect(summary).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(summary).toHaveCount(0)
  await expect(button(page, "总结")).toBeFocused()
  await expect.poll(scroll).toBe(75)
  await expect(editor(page)).toHaveValue("稍后追问")
  await page.setViewportSize({ width: 320, height: 568 })
  await hit(page, "总结")
  await expect(source).toBeInViewport()
  await page.screenshot({ path: testInfo.outputPath("summary-320.png") })
  await source.click()
  await expect(mark).toBeInViewport()
  await page.keyboard.press("Escape")
  await expect(source).toBeFocused()
  await hit(page, "讨论")
  await fits(page)
  expect(writes).toEqual([])
})

test("Older text-only summaries survive a pending round and a failed summary stays recoverable", async ({
  page,
}) => {
  await start(page)
  await ask(page, "旧版总结如何展示")
  await expect(synthesis(page)).toBeVisible({ timeout: 15000 })
  const path = `/api/topics/${new URL(page.url()).hash.slice("#topic/".length)}`
  const response = await page.request.get(path, { headers: { "X-Flume-Client": "1" } })
  expect(response.status()).toBe(200)
  const topic: unknown = await response.json()
  if (!isTopic(topic)) throw new Error("Invalid discussion fixture")
  const first = topic.rounds[0]
  const answer = topic.dialogue.find((t) => t.client_id === first?.summary.id)
  if (!first || !answer) throw new Error("Missing synthesis in fixture")
  answer.answer = "**原始结论**保留草稿。"
  const pending = {
    ...first,
    posts: [],
    summary: {
      ...first.summary,
      id: randomUUID(),
      turn_id: null,
      receipt: null,
      bundle: null,
      status: "collecting" as const,
    },
  }
  topic.rounds.push(pending)
  topic.info.state = "collecting"
  await page.route(path, (route) => route.fulfill({ json: topic }))
  async function reopenSummary() {
    await hit(page, "新会话")
    const updated = page.waitForResponse(path)
    await page
      .getByRole("navigation", { name: "会话导航" })
      .getByRole("button", { name: /旧版总结如何展示/ })
      .click()
    await updated
    await hit(page, "总结")
  }
  await reopenSummary()
  const summary = page.getByRole("region", { name: "讨论总结" })
  await expect(summary.getByRole("status")).toContainText("第 2 轮 · 收集中")
  await expect(summary).toContainText("第 1 轮")
  await expect(summary.locator(".prose strong")).toHaveText("原始结论")
  await expect(summary.locator(".points")).toHaveCount(0)
  topic.rounds = [first]
  topic.dialogue = []
  first.summary.status = "failed"
  first.summary.error = "综合未送达"
  topic.info.state = "failed"
  await reopenSummary()
  await expect(summary).toContainText("综合未送达")
  await expect(summary.locator(".prose")).toHaveCount(0)
  await hit(page, "回到讨论")
  await expect(editor(page)).toBeVisible()
})

test("Per-assistant levels persist for the next Web and skill task while an active task keeps its settings", async ({
  page,
}, testInfo) => {
  test.setTimeout(45000)
  await start(page)
  const remote = await again(page)
  await hit(page, "Claude 默认强度")
  const panel = page.getByRole("dialog", { name: "助手强度" })
  await expect(panel.getByText(/仅接入 Opus/)).toBeVisible()
  await expect(panel.locator(".level-choice:disabled")).toHaveCount(3)
  await expect(panel.getByRole("button", { name: /原生 .*原生默认/ })).toHaveAttribute("aria-pressed", "true")
  await page.screenshot({ path: testInfo.outputPath("opus-locked.png") })
  await page.keyboard.press("Escape")
  await changeLevel(page, "Antigravity", "L1 快速")
  await expect(button(remote, "Antigravity 默认强度")).toContainText("L1 快速")
  await expect(button(page, "Claude 默认强度")).toContainText("原生默认")
  await expect(button(page, "Codex 默认强度")).toContainText("L3 深度")
  await hit(page, "Claude")
  await ask(page, "live discussion")
  const receipt = page.locator(".model-receipt").first()
  await expect(receipt).toContainText("L1 快速")
  await expect(receipt).toContainText("low")
  await changeLevel(page, "Antigravity", "L3 深度")
  await expect(button(page, "Antigravity 默认强度")).toContainText("xhigh")
  await expect(page.locator(".prose").first()).toContainText("live discussion")
  await expect(receipt).toContainText("L1 快速")
  await ask(page, "next question")
  await expect(page.locator(".model-receipt").nth(1)).toContainText("L3 深度")
  await expect(page.locator(".prose").nth(1)).toContainText("本会话近期问答摘录")
  const answer = runSkill(origin, ["ask", "agy"], "settings")
  expect(answer).toMatchObject({
    actual: { level: "deep", model: "gemini-4-neon", reasoning_effort: "xhigh" },
    answer: expect.stringContaining("/gemini-4-neon/xhigh|"),
  })
  await page.screenshot({ path: testInfo.outputPath("level-history.png") })
  await hit(page, "Antigravity 默认强度")
  // Returning to native settings does not depend on an adapter being ready.
  const refreshPath = "**/api/harnesses/agy?refresh=true"
  let resume: (() => void) | undefined
  const paused = new Promise<void>((resolve) => {
    resume = resolve
  })
  await page.route(refreshPath, async (route) => {
    await paused
    await route.continue()
  })
  const loading = page.waitForRequest(refreshPath)
  await hit(page, "重新检测模型和思考深度")
  await loading
  try {
    await panel.locator(".level-choice").filter({ hasText: "原生" }).click()
    await expect(panel.locator(".level-note")).toContainText("已保存")
    await expect(button(remote, "Antigravity 默认强度")).toContainText("原生")
  } finally {
    resume?.()
  }
  await expect(panel.locator("fieldset[aria-busy=false]")).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(receipt).toContainText("L1 快速")
  await page.setViewportSize({ width: 320, height: 568 })
  await hit(page, "助手强度")
  await panel.getByRole("button", { name: "Codex", exact: true }).click()
  await expect(panel.locator(".level-choice").nth(2)).toContainText("medium")
  await expect.poll(() => panel.evaluate((e) => e.scrollWidth <= e.clientWidth)).toBe(true)
  await page.screenshot({ path: testInfo.outputPath("level-320.png") })
  await page.keyboard.press("Escape")
  await fits(page)
})

test("Reasons, disagreements, revisions and later replies lead back to the actual speakers", async ({
  page,
}, testInfo) => {
  await start(page)
  await ask(page, "消息入队后没收到回执，要不要立刻重发？")
  await expect(synthesis(page)).toBeVisible({ timeout: 15000 })
  const path = `/api/topics/${new URL(page.url()).hash.slice("#topic/".length)}`
  const response = await page.request.get(path, { headers: { "X-Flume-Client": "1" } })
  const topic: unknown = await response.json()
  if (!isTopic(topic)) throw new Error("Invalid discussion fixture")
  const round = topic.rounds[0]
  const first = round?.posts[0]
  const claude = first?.replies.find((r) => r.agent === "claude")
  const agy = first?.replies.find((r) => r.agent === "agy")
  const turn = topic.dialogue.find((t) => t.client_id === round?.summary.id)
  if (!round || !first || !claude || !agy || !turn?.completed_at) throw new Error("Incomplete fixture")
  claude.text = "网络恢复后直接重发。"
  agy.text = "入队只说明请求进入队列。回执丢失时，消息可能已经送达。"
  const revised = {
    ...claude,
    id: randomUUID(),
    text: "原先建议网络恢复后直接重发。现在改为先核对回执，避免重复发送。",
  }
  const late = { ...agy, id: randomUUID(), updated_at: turn.completed_at + 2, text: "还要核对消息内容。" }
  round.posts.push(
    {
      ...first,
      request: { ...first.request, id: randomUUID(), to: "claude", question: "如果只是回执丢了呢？" },
      replies: [revised],
    },
    {
      ...first,
      request: { ...first.request, id: randomUUID(), to: "agy", question: "还有哪些例外？" },
      created_at: late.updated_at,
      replies: [late],
    },
  )
  turn.answer = [
    "先查接收方的记录，确认未送达后再重发。",
    "结论要点",
    "- 【建议】缺少回执时，先查记录再决定是否重发。",
    "  依据：队列只能证明收到请求，无法确认消息已经送达。——agy#1：「入队只说明请求进入队列。」",
    "  分歧：自动重发恢复更快，但可能让对方收到两次。——claude#1：「网络恢复后直接重发。」；agy#1：「回执丢失时，消息可能已经送达。」",
    "  改判：Claude 考虑到回执可能丢失，撤回了直接重发的建议。——claude#2：「现在改为先核对回执，避免重复发送。」",
  ].join("\n")
  await page.route(path, (r) => r.fulfill({ json: topic }))
  await hit(page, "新会话")
  await page.locator(".session-row").filter({ hasText: "消息入队后没收到回执" }).click()
  await expect(page.locator(".claim .reason")).toHaveCount(3)
  await hit(page, "总结")
  const panel = page.getByRole("region", { name: "讨论总结" })
  await expect(panel.locator(".reason span")).toHaveText(["依据", "分歧", "改判"])
  await expect(panel.locator(".summary-update")).toContainText("1 条回复未纳入总结")
  await expect(panel.locator(".reference")).toHaveCount(4)
  await expect(panel.locator(".points-heading")).toContainText("点引文看原话")
  await expect(button(page, "标出引文")).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath("reasons-1440.png"), animations: "disabled" })
  await hit(page, "查看 Claude 的原话 2")
  await expect(button(page, "标出引文")).toBeVisible()
  await expect(page.locator(`[data-answer="${claude.id}"] mark[data-focused]`)).toBeInViewport()
  await expect(page.locator(".restore-claim")).toContainText("分歧")
  await hit(page, "下一处原话")
  await expect(page.locator(`[data-answer="${agy.id}"] mark[data-focused]`)).toContainText("回执丢失")
  await hit(page, "下一处原话")
  const source = page.locator(`[data-answer="${revised.id}"] mark[data-focused]`)
  await expect(source).toBeInViewport()
  await source.click()
  await expect(page.locator(".quote-card .reason")).toContainText("撤回了直接重发")
  await page.screenshot({ path: testInfo.outputPath("reasons-quote.png"), animations: "disabled" })
  await page.keyboard.press("Escape")
  await hit(page, "回到总结")
  await panel.locator(".summary-update button").click()
  await expect(page.locator(`[data-answer="${late.id}"][data-located]`)).toBeInViewport()
  await hit(page, "回到总结")
  await page.setViewportSize({ width: 375, height: 812 })
  expect(await panel.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
  await page.screenshot({ path: testInfo.outputPath("reasons-375.png") })
  await hit(page, "查看 Claude 的原话 4")
  await expect(source).toBeInViewport()
  await page.setViewportSize({ width: 320, height: 568 })
  expect(
    await button(page, "会话").evaluate((button) => {
      const text = document.createRange()
      text.selectNodeContents(button)
      return text.getBoundingClientRect().height
    }),
  ).toBeLessThanOrEqual(24)
  await expect(button(page, "标出引文")).toBeInViewport({ ratio: 1 })
  await expect(button(page, "新会话")).toBeInViewport({ ratio: 1 })
  const claim = page.locator(".restore-claim")
  expect(
    await claim.evaluate((el) => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight),
  ).toBe(true)
  await expect(button(page, "回到总结")).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: testInfo.outputPath("source-320.png") })
  await hit(page, "回到总结")
  await expect(button(page, "查看 Claude 的原话 4")).toBeFocused()
})

test("Every citation focuses the right sentence even if another excerpt is already marked", async ({
  page,
}) => {
  await start(page)
  await ask(page, "多条原话定位")
  await expect(synthesis(page)).toBeVisible({ timeout: 15000 })
  const path = `/api/topics/${new URL(page.url()).hash.slice("#topic/".length)}`
  const response = await page.request.get(path, { headers: { "X-Flume-Client": "1" } })
  const topic: unknown = await response.json()
  if (!isTopic(topic)) throw new Error("Invalid topic")
  const round = topic.rounds[0]
  const post = round?.posts[0]
  const reply = post?.replies.find((r) => r.agent === "claude")
  const summary = topic.dialogue.find((t) => t.client_id === round?.summary.id)
  if (!reply || !summary) throw new Error("Incomplete fixture")
  reply.text = `第一句说明。\n\n${"跟进情况。\n\n".repeat(50)}最后一句原话。`
  summary.answer = [
    "结论要点",
    "- 【未核实】第一条。——claude：「第一句说明」",
    "- 【有分歧】另一条。——claude：「最后一句原话。」；claude：「第一句说明。」",
  ].join("\n")
  await page.route(path, (r) => r.fulfill({ json: topic }))
  await hit(page, "新会话")
  const loaded = page.waitForResponse(path)
  await page.locator(".session-row").filter({ hasText: "多条原话定位" }).click()
  await loaded
  await expect(page.locator(".prose mark")).toHaveCount(2)
  await hit(page, "查看 Claude 的原话 2")
  const active = page.locator("mark[data-focused]")
  await expect(active).toHaveText("最后一句原话")
  await expect(active).toBeInViewport()
  await expect(page.locator(".prose mark").first()).not.toBeInViewport()
  const dock = page.locator(".restore")
  await expect(dock.locator(".restore-claim")).toHaveText("有分歧另一条。")
  await expect(dock.locator(".trail")).toContainText("Claude 1/2")
  await hit(page, "下一处原话")
  await expect(active).toHaveText("第一句说明")
  await expect(active).toBeInViewport()
  await expect(dock.locator(".trail")).toContainText("Claude 2/2")
  await hit(page, "下一处原话")
  await expect(active).toHaveText("最后一句原话")
  await hit(page, "回到结论")
  await expect(active).toHaveCount(0)
  await expect(page.locator(".prose mark")).toHaveCount(2)

  // A passive highlight explains itself and leads back to every conclusion citing it.
  const shared = page.locator(".prose mark", { hasText: "第一句说明" })
  await shared.scrollIntoViewIfNeeded()
  await shared.click()
  const card = page.getByRole("dialog", { name: "引用 Claude 这句原话的结论" })
  await expect(card.locator(".quote-claim")).toHaveText([/未核实第一条。/, /有分歧另一条。/])
  await card.getByRole("button", { name: "查看结论" }).nth(1).click()
  await expect(card).toHaveCount(0)
  const located = page.locator(".claim[data-located]")
  await expect(located).toContainText("另一条。")
  await expect(located).toBeInViewport()
  await hit(page, "回到原文")
  await expect(shared).toBeInViewport()
  await shared.focus()
  await page.keyboard.press("Enter")
  await expect(card.getByRole("button", { name: "查看结论" }).first()).toBeFocused()
  await page.keyboard.press("Escape")
  await expect(card).toHaveCount(0)
  await expect(shared).toBeFocused()
  await hit(page, "标出引文")
  await expect(page.locator(".prose mark")).toHaveCount(0)
  await hit(page, "总结")
  await hit(page, "查看 Claude 的原话 1")
  await expect(active).toHaveText("第一句说明")
  await expect(active).toBeInViewport()
  await hit(page, "回到总结")
  await expect(page.locator(".prose mark")).toHaveCount(0)
})
