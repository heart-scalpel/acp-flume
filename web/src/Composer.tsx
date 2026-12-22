import { type KeyboardEvent as ReactKey, useEffect, useLayoutEffect, useRef, useState } from "react"
import { type Action, Actions } from "./Actions"
import type { Agent } from "./contract"
import { ContextDialog } from "./Dialogs"
import { chooseMembers, type Draft, type Edit, mention, type Room, removeQuote } from "./drafts"
import { AgentIcon, Icon, modeOf, nameOf, Retry, Tool } from "./ui"

type Props = {
  agents: Agent[]
  room?: Room
  draft: Draft
  edit: Edit
  commit: () => void
  sending: boolean
  error?: string
  offline: boolean
  actions: Action[]
  chooseRoute?: () => void
  stop?: () => void
  focus: number
}
function Destination({ id }: { id: string }) {
  if (id === "none") return <Icon name="note" size={17} />
  if (id === "reviewers") return <Icon name="at" size={17} />
  if (id === "all") return <Icon name="newRound" size={17} />
  return <AgentIcon agent={id} size={17} />
}
function caption(draft: Draft) {
  if (!draft.members.length) return "请选择一位或多位助手"
  if (draft.members.length === 1) return `与 ${nameOf(draft.members[0] ?? "")} 单独对话`
  return draft.hosted ? "成员共享讨论，Codex 主持两轮互评后综合" : "成员共享讨论，各自回答，由 Codex 综合"
}
export function Composer({
  agents,
  room,
  draft,
  edit,
  commit,
  sending,
  error,
  offline,
  actions,
  chooseRoute,
  stop,
  focus,
}: Props) {
  const [open, toggle] = useState(false)
  const [cursor, point] = useState(0)
  const [contextOpen, showContext] = useState(false)
  const [titleOpen, showTitle] = useState(false)
  const field = useRef<HTMLTextAreaElement>(null)
  const wrap = useRef<HTMLDivElement>(null)
  const composing = useRef(false)
  const { question, context, to, members } = draft
  const starting = !room
  const group = room ? "rounds" in room : members.length > 1
  const session = room && "turns" in room ? room : undefined
  const topic = room && "rounds" in room ? room : undefined
  const hasProject = session?.turns.some((t) => t.request.project)
  const targets = topic ? ["none", ...members, "codex", "reviewers", "all"] : []
  const revise = !!topic && to === "all"
  const tooLong = question.length + context.length > 15000
  const unresolved = topic && /^@[\w.-]+(?:\s|$)/.test(question)
  const missing = !topic && members.some((m) => !agents.some((a) => a.name === m))
  const issue =
    context.length > 8000
      ? "引用超过 8,000 字，请点开引文缩短，或选中部分原话再引用。"
      : tooLong
        ? "问题和上下文合计不能超过 15,000 字"
        : missing
          ? "此助手未启用，请新建讨论或更换助手。"
          : unresolved
            ? "请在 @ 后输入成员名和空格，或直接选择接收人。"
            : null
  const canSend =
    !!question.trim() &&
    members.length > 0 &&
    !issue &&
    !offline &&
    !sending &&
    !stop &&
    (!topic || topic.rounds.length > 0)

  useLayoutEffect(() => {
    const el = field.current
    if (!el) return
    function resize() {
      if (!el) return
      el.style.height = "auto"
      if (el.value) el.style.height = `${el.scrollHeight}px`
    }
    if (el.value === question) resize()
    window.addEventListener("resize", resize)
    return () => window.removeEventListener("resize", resize)
  }, [question])
  useEffect(() => {
    if (starting || focus > 0) field.current?.focus({ preventScroll: true })
  }, [focus, starting])
  useEffect(() => {
    if (!open) return
    const close = (event: Event) => {
      if (
        event.target instanceof Element &&
        (!wrap.current?.contains(event.target) || event.target.closest(".send-actions,.quoting"))
      )
        toggle(false)
    }
    document.addEventListener("pointerdown", close)
    document.addEventListener("focusin", close)
    return () => {
      document.removeEventListener("pointerdown", close)
      document.removeEventListener("focusin", close)
    }
  }, [open])
  function pick(name: string) {
    edit({
      to: name,
      question: question.replace(/^@[\w.-]+(?:\s+|$)/, "").replace(/@$/, ""),
      hosted: false,
      change: name === "all" ? false : draft.change,
    })
    toggle(false)
    field.current?.focus()
  }
  function keys(e: ReactKey<HTMLElement>) {
    if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229 || composing.current) return
    if (open) {
      if (e.key === "Escape") {
        e.preventDefault()
        e.stopPropagation()
        toggle(false)
        if (question.endsWith("@")) edit({ question: question.slice(0, -1) })
        field.current?.focus()
      }
      if (e.key === "ArrowUp" || e.key === "ArrowDown") {
        e.preventDefault()
        const index = (cursor + (e.key === "ArrowDown" ? 1 : -1) + targets.length) % targets.length
        point(index)
        wrap.current
          ?.querySelectorAll<HTMLButtonElement>(".options button")
          [index]?.scrollIntoView({ block: "nearest" })
      }
      if (e.key === "Enter") {
        e.preventDefault()
        const chosen = targets[cursor]
        if (chosen) pick(chosen)
      }
      if (e.key === "Tab") toggle(false)
      return
    }
    if (e.key === "Enter" && !e.shiftKey && e.target === field.current) {
      e.preventDefault()
      if (canSend) commit()
    }
  }

  const menu: Action[] = [
    { label: context ? "编辑上下文" : "补充上下文", icon: "clip", run: () => showContext(true) },
  ]
  if (starting && group) menu.push({ label: "设置讨论标题", icon: "write", run: () => showTitle(true) })
  if (group)
    menu.push(
      starting || revise
        ? {
            label: "Codex 主持两轮互评",
            icon: "discuss",
            run: () => edit({ hosted: !draft.hosted }),
            pressed: draft.hosted,
          }
        : {
            label: "更新共同要求",
            icon: "note",
            run: () => edit({ change: !draft.change }),
            pressed: draft.change,
          },
    )
  if (chooseRoute) {
    menu.push({
      label: `回传位置，${draft.route.title}`,
      icon: "route",
      run: chooseRoute,
      disabled: sending || offline,
    })
  }
  menu.push(...actions)
  const route = chooseRoute && draft.route.id !== "web" ? draft.route : undefined
  const hint = revise
    ? draft.hosted
      ? "新一轮由 Codex 主持两轮互评"
      : "将结束旧轮并重新邀请全体助手"
    : draft.change
      ? "这条消息将更新共同要求"
      : to === "none"
        ? "全员可见，无人需要回答"
        : to === "reviewers"
          ? "本轮可用助手回答，不自动综合"
          : `全员可见，仅 ${nameOf(to)} 回答`
  const agent = nameOf(members[0] ?? "")
  const placeholder = starting
    ? "写下想讨论的问题…"
    : hasProject
      ? "在临时目录中追问，操作项目请回到 Codex。"
      : session
        ? `向 ${agent} 追问…`
        : revise
          ? "写下本轮新要求…"
          : "继续讨论…"
  return (
    <>
      <div className={starting ? "composer starter" : "composer"} ref={wrap}>
        {error && <Retry message={error} retry={commit} disabled={!canSend} />}
        {starting && group && (titleOpen || draft.title) && (
          <div className="quoting">
            <Icon name="write" size={16} />
            <input
              aria-label="讨论标题"
              placeholder="讨论标题（选填）"
              value={draft.title}
              maxLength={100}
              onChange={(e) => edit({ title: e.currentTarget.value })}
              disabled={sending}
            />
            <Tool
              name="close"
              label="移除讨论标题"
              onClick={() => {
                edit({ title: "" })
                showTitle(false)
              }}
              disabled={sending}
            />
          </div>
        )}
        {context && (
          <div className="quoting">
            <Icon name={draft.beforeQuote ? "quote" : "clip"} size={15} />
            <button
              type="button"
              className="context-edit"
              onClick={() => showContext(true)}
              disabled={sending}
              aria-label="编辑上下文"
            >
              <span>{context.replace(/^引用 ([^\n]+) 的回复\n/, "$1 · ")}</span>
            </button>
            <Tool
              name="close"
              label={draft.beforeQuote ? "取消引用" : "移除上下文"}
              size={15}
              disabled={sending}
              onClick={() => {
                edit(removeQuote(draft))
                field.current?.focus()
              }}
            />
          </div>
        )}
        <div className="typing">
          {topic && (
            <div className="target">
              <button
                type="button"
                className="recipient"
                disabled={sending}
                aria-expanded={open}
                title={hint}
                aria-label={`接收人 · ${nameOf(to)}`}
                onKeyDown={keys}
                onClick={() => {
                  point(Math.max(0, targets.indexOf(to)))
                  toggle(!open)
                }}
              >
                <Destination id={to} />
                <span>{nameOf(to)}</span>
                <Icon name="down" size={14} />
              </button>
              {open && (
                <div className="options">
                  {targets.map((name, index) => (
                    <button
                      key={name}
                      type="button"
                      aria-pressed={name === to}
                      aria-label={nameOf(name)}
                      onKeyDown={keys}
                      className={cursor === index ? "chosen" : ""}
                      onPointerMove={() => point(index)}
                      onFocus={() => point(index)}
                      onClick={() => pick(name)}
                    >
                      <Destination id={name} />
                      <span>{nameOf(name)}</span>
                      {name === "all" ? (
                        <small>重新评审并综合</small>
                      ) : name === "none" ? (
                        <small>无需回答</small>
                      ) : null}
                      {name === to && <Icon name="check" size={15} />}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}
          <textarea
            ref={field}
            rows={1}
            aria-label="讨论输入框"
            maxLength={8000}
            value={question}
            placeholder={placeholder}
            disabled={sending}
            onKeyDown={keys}
            onCompositionStart={() => {
              composing.current = true
            }}
            onCompositionEnd={() => {
              composing.current = false
            }}
            onChange={(e) => {
              const text = e.currentTarget.value
              edit(topic && !composing.current ? mention(text, members) : { question: text })
              if (topic && text.endsWith("@") && !composing.current) {
                point(0)
                toggle(true)
              } else toggle(false)
            }}
          />
          {starting && (
            <fieldset className="people" aria-label="选择助手">
              {agents.map((a) => (
                <button
                  key={a.name}
                  type="button"
                  title={modeOf(a)}
                  aria-pressed={members.includes(a.name)}
                  disabled={
                    sending || (!members.includes(a.name) && members.length >= 6 && a.name !== "codex")
                  }
                  onClick={() => {
                    const next = chooseMembers(members, a.name)
                    edit({ members: next, hosted: next.length > 1 && draft.hosted })
                  }}
                >
                  <AgentIcon agent={a.name} size={17} />
                  {nameOf(a.name)}
                  {members.includes(a.name) && <Icon name="check" size={13} />}
                </button>
              ))}
            </fieldset>
          )}
          <div className="send-actions">
            <Actions label="更多操作" items={menu} disabled={sending} />
            {stop ? (
              <Tool
                label="停止回复"
                name="stop"
                className="send"
                onClick={stop}
                size={19}
                disabled={offline || sending}
              />
            ) : (
              <Tool
                label="发送"
                name={sending ? "pending" : "send"}
                className="send"
                size={20}
                disabled={!canSend}
                onClick={() => {
                  toggle(false)
                  commit()
                }}
              />
            )}
          </div>
        </div>
        {issue ? (
          <p className="limit" role="alert">
            {issue}
          </p>
        ) : question.length === 8000 ? (
          <p className="limit">已达到 8,000 字上限</p>
        ) : null}
        {(starting || route || (topic && (revise || draft.change || !!question))) && (
          <div className="who-caption" role="status">
            {starting ? caption(draft) : topic ? hint : null}
            {route && (
              <button
                type="button"
                className="route-badge"
                onClick={chooseRoute}
                disabled={sending || offline}
              >
                <Icon name="route" size={13} />
                <span>回传至 {route.title}</span>
              </button>
            )}
          </div>
        )}
      </div>
      {contextOpen && (
        <ContextDialog
          initial={context}
          limit={Math.min(8000, 15000 - question.length)}
          close={() => showContext(false)}
          save={(value) => {
            edit(value ? { context: value } : removeQuote(draft))
            showContext(false)
            field.current?.focus()
          }}
        />
      )}
    </>
  )
}
