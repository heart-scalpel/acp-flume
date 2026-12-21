import { type ReactNode, useRef } from "react"
import { type Action, Actions, preserveSelection } from "./Actions"
import { usePreview } from "./api"
import type { Delivery, Exchange, Reply } from "./contract"
import { ModelReceipt } from "./Levels"
import Prose from "./Prose"
import { useReading } from "./Reader"
import { AgentIcon, Icon, nameOf, Tool, timeOf, useCopy } from "./ui"

export type Quote = (author: string, text: string, partner?: string) => void

export function Question({
  text,
  title,
  source,
  context,
  first = false,
}: {
  text: string
  title?: string
  source?: string
  context?: string
  first?: boolean
}) {
  const customTitle = title && !text.trim().replace(/\s+/g, " ").startsWith(title)
  const heading = first
    ? !customTitle && text.length <= 82 && !text.includes("\n")
      ? text
      : title || text
    : ""
  return (
    <>
      {heading && <h1 className="question">{heading}</h1>}
      {(!first || text !== heading || source) && (
        <div className={first ? "brief" : "followup"}>
          {source && <small>{source}</small>}
          {text !== heading && <p className="question">{text}</p>}
        </div>
      )}
      {context && (
        <details className="context">
          <summary>
            {context.startsWith("引用 ") ? "引用原话" : "已附上下文"} · {context.length} 字
          </summary>
          <blockquote>{context}</blockquote>
        </details>
      )}
    </>
  )
}

export function CodexLink({ id, origin = false }: { id: string; origin?: boolean }) {
  const label = origin ? "打开发起聊天" : "打开 Codex"
  return (
    <a className="open-link" href={`codex://threads/${id}`} title={label} aria-label={label}>
      <Icon name="openLink" size={16} />
    </a>
  )
}

function Receipt({ delivery }: { delivery: Delivery }) {
  const pending = delivery.status === "sending"
  const name = delivery.thread?.title || (delivery.target === "new" ? "新聊天" : delivery.target.slice(-8))
  const error = delivery.status === "unknown" || delivery.status === "failed"
  const status = {
    sending: "正在回传",
    queued: "已排队",
    sent: "已发送",
    unknown: "回传待核对",
    failed: "回传失败",
  }
  return (
    <>
      <p className="receipt" role="status">
        {pending ? <span className="spinner" /> : <Icon name="route" size={14} />}
        <span className={error ? "danger" : undefined}>{status[delivery.status]}</span> ·{" "}
        {!pending && delivery.thread ? (
          <a
            className="to-codex"
            href={`codex://threads/${delivery.thread.id}`}
            title={`在 Codex 中打开「${name}」`}
          >
            <span>{name}</span>
            <Icon name="openLink" size={13} />
          </a>
        ) : (
          <span>{name}</span>
        )}
      </p>
      {delivery.error && (
        <p className="problem" role="alert">
          {delivery.error}
        </p>
      )}
    </>
  )
}
function Preview({ turn }: { turn: Exchange }) {
  const preview = usePreview(turn.request.id)
  const text = preview.data?.answer ?? turn.answer
  return (
    <>
      <p className="waiting" role="status">
        {turn.request.project ? "项目任务进行中" : "正在回复…"}
      </p>
      {text && <div className="preview">{text}</div>}
      {preview.error && (
        <p className="problem" role="alert">
          {preview.error.message}
        </p>
      )}
    </>
  )
}

export function Answer({
  agent,
  id,
  when,
  text,
  quote,
  partner,
  tag,
  link,
  children,
  actions = [],
  note,
  deliver,
  disabled = false,
  original,
  execution,
}: {
  agent: string
  id: string
  when: number
  text: string
  quote: Quote
  partner?: string
  tag?: string
  link?: ReactNode
  children?: ReactNode
  actions?: Action[]
  note?: string
  deliver?: () => void
  disabled?: boolean
  original?: string
  execution?: Exchange | Reply
}) {
  const body = useRef<HTMLElement>(null)
  const { active, highlights, finish } = useReading()
  const copy = useCopy(original ?? text)
  const anchor = active?.answer === id ? active.anchor : undefined
  const sources = highlights?.get(id)
  const anchors = anchor ? [{ ...anchor, focused: true }, ...(sources ?? [])] : sources
  const name = nameOf(agent)
  function cite(to?: string) {
    const selection = window.getSelection()
    const prose = body.current?.querySelector(".prose")
    const within =
      selection?.rangeCount === 1 && prose?.contains(selection.getRangeAt(0).commonAncestorContainer)
    const selected = within ? selection?.getRangeAt(0).toString().trim() : ""
    finish()
    quote(agent, selected || original || text, to)
  }
  const menu: Action[] = [{ label: copy.label, icon: "copy", run: copy.copy }]
  if (partner || deliver) menu.push({ label: "引用原话", icon: "quote", run: () => cite(), disabled })
  menu.push(...actions)
  return (
    <article
      ref={body}
      className={tag === "综合" ? "answer verdict" : "answer"}
      data-brief={tag === "综合" && text.length <= 55 && !text.includes("\n") ? "" : undefined}
      data-answer={id}
      tabIndex={active?.answer === id ? -1 : undefined}
      data-located={active?.answer === id && !anchor ? "" : undefined}
    >
      <header className="byline">
        <AgentIcon agent={agent} />
        <h2 aria-label={tag ? `${name} ${tag}` : undefined}>{name}</h2>
        {tag ? (
          <span>{tag}</span>
        ) : (
          <time dateTime={new Date(when).toISOString()}>{timeOf.format(when)}</time>
        )}
        {link}
        {(text || original) && (
          <div className="actions">
            {copy.feedback && <span role="status">{copy.feedback}</span>}
            {deliver ? (
              <button type="button" className="relay" onClick={deliver} disabled={disabled}>
                回传
              </button>
            ) : partner ? (
              <button
                type="button"
                className="relay"
                onMouseDown={preserveSelection}
                onClick={() => cite(partner)}
                disabled={disabled}
              >
                请 {nameOf(partner)} 回应
              </button>
            ) : (
              <Tool
                label={tag === "综合" ? "引用综合结论" : `引用 ${name} 的发言`}
                name="quote"
                size={16}
                onMouseDown={preserveSelection}
                onClick={() => cite()}
                disabled={disabled}
              />
            )}
            <Actions label={`${name}${tag ?? ""} 回复操作`} items={menu} note={note} />
          </div>
        )}
      </header>
      {execution && (
        <ModelReceipt
          actual={execution.actual}
          preset={execution.preset}
          running={execution.status === "running"}
        />
      )}
      {text && <Prose text={text} anchors={anchors} />}
      {children}
    </article>
  )
}

export function Transcript({
  turns,
  title,
  origin,
  quote,
  deliver,
  retry,
  busy,
}: {
  turns: Exchange[]
  title: string
  origin: string | null
  quote: Quote
  deliver: (turn: Exchange) => void
  retry: (turn: Exchange) => void
  busy: boolean
}) {
  return (
    <>
      {turns.map((turn, index) => {
        const { request, status } = turn
        const from = request.source_thread
          ? request.project
            ? "来自 Codex · 项目任务"
            : "来自 Codex"
          : undefined
        return (
          <div className="turn" key={request.id}>
            <Question
              text={request.question}
              title={title}
              source={from}
              context={request.context}
              first={index === 0}
            />
            <div className="voices">
              <Answer
                id={request.id}
                execution={turn}
                agent={request.agent}
                when={turn.created_at}
                text={status === "completed" ? turn.answer : ""}
                quote={quote}
                link={origin && index === 0 ? <CodexLink id={origin} origin /> : null}
                deliver={() => deliver(turn)}
                disabled={busy || turn.deliveries.some((delivery) => delivery.status === "sending")}
              >
                {status === "running" && <Preview turn={turn} />}
                {status === "completed" && (
                  <>
                    {turn.received ? (
                      <p className="receipt">发起聊天已接收</p>
                    ) : (
                      turn.destination === "inline" && <p className="receipt">等待发起聊天接收</p>
                    )}
                    {turn.deliveries.map((item) => (
                      <Receipt key={item.id} delivery={item} />
                    ))}
                  </>
                )}
                {(status === "failed" || status === "cancelled") && (
                  <div role="status" className="interrupted">
                    <span>
                      {turn.error ?? (request.project ? "已停止。请在 Codex 中核对项目改动。" : "已停止回复")}
                    </span>
                    {!request.project && (
                      <button type="button" disabled={busy} onClick={() => retry(turn)}>
                        <Icon name="retry" size={14} />
                        重新发送
                      </button>
                    )}
                  </div>
                )}
              </Answer>
            </div>
          </div>
        )
      })}
    </>
  )
}
