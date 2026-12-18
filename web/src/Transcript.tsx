import {
  ArrowDown,
  ArrowLeft,
  ArrowUpRight,
  ChevronRight,
  CornerUpLeft,
  FileText,
  RefreshCw,
} from "lucide-react"
import { lazy, type ReactNode, Suspense, useLayoutEffect, useRef, useState } from "react"
import { usePreview } from "./api"
import type { Delivery, Exchange } from "./contract"
import type { Anchor } from "./points"
import { nearEnd, type Source, useReading } from "./Reader"
import { AgentIcon, CopyButton, nameOf, timeOf } from "./ui"

const Formatted = lazy(() => import("./Prose"))

function Receipt({ delivery }: { delivery: Delivery }) {
  const pending = delivery.status === "sending"
  const name = delivery.thread?.title || (delivery.target === "new" ? "新聊天" : delivery.target.slice(-8))
  const error = delivery.status === "unknown" || delivery.status === "failed"
  const label = {
    sending: "正在回传",
    queued: "已排队",
    sent: "已发送",
    unknown: "回传待核对",
    failed: "回传失败",
  }
  return (
    <>
      <span className="receipt" role="status">
        {pending ? <span className="spinner" /> : <CornerUpLeft size={13} />}
        <span className={error ? "danger" : undefined}>{label[delivery.status]}</span> ·{" "}
        {!pending && delivery.thread ? (
          <a
            className="to-codex"
            href={`codex://threads/${delivery.thread.id}`}
            title={`在 Codex 中打开「${name}」`}
          >
            <span>{name}</span>
            <ArrowUpRight size={13} />
          </a>
        ) : (
          <span>{name}</span>
        )}
      </span>
      {delivery.error && (
        <p className="delivery-error" role="alert">
          {delivery.error}
        </p>
      )}
    </>
  )
}

export function Prose({ text, ...source }: Source & { text: string; anchors?: Anchor[] }) {
  return (
    <Suspense fallback={<div className="preview">{text}</div>}>
      <Formatted text={text} {...source} />
    </Suspense>
  )
}

function Preview({ turn }: { turn: Exchange }) {
  const { data } = usePreview(turn.request.id)
  const text = data?.answer ?? turn.answer
  return text ? <div className="preview">{text}</div> : null
}

function Reply({
  turn,
  retry,
  send,
  busy,
}: {
  turn: Exchange
  retry: () => void
  send: () => void
  busy: boolean
}) {
  const { request, status } = turn
  const sending = turn.deliveries.some((item) => item.status === "sending")
  return (
    <article className="exchange">
      <div className="question-block">
        <div className="meta">
          {request.source_thread && (
            <span className="from-codex">
              <ArrowUpRight size={13} />
              {request.project ? "来自 Codex · 项目任务" : "来自 Codex"}
            </span>
          )}
          <time dateTime={new Date(turn.created_at).toISOString()}>{timeOf.format(turn.created_at)}</time>
        </div>
        <div className="question">
          {request.question}
          {request.context && (
            <details className="attached">
              <summary>
                <FileText size={14} />
                已附上下文 · {request.context.length} 字<ChevronRight size={14} />
              </summary>
              <div>{request.context}</div>
            </details>
          )}
        </div>
      </div>
      <div className="answer">
        <div className="answer-head">
          <span className="agent-avatar">
            <AgentIcon agent={request.agent} size={17} />
          </span>
          <h3>{nameOf(request.agent)}</h3>
          {status === "running" && (
            <span className="working" role="status">
              <span className="spinner" />
              {request.project ? "项目任务进行中" : "正在回复"}
            </span>
          )}
        </div>
        {status === "completed" && (
          <>
            <Prose text={turn.answer} id={request.id} when={turn.created_at} />
            <div className="reply-actions">
              <CopyButton text={turn.answer} />
              <button type="button" disabled={sending} className="quiet small" onClick={send}>
                <CornerUpLeft size={15} />
                回传
              </button>
              {turn.destination === "web" && !turn.deliveries.length && (
                <span className="local-result">仅在 Web</span>
              )}
              {turn.received && (
                <span className="receipt">
                  <span className="dot" />
                  发起聊天已接收
                </span>
              )}
              {turn.destination === "inline" && !turn.received && (
                <span className="receipt">等待发起聊天接收</span>
              )}
              {turn.deliveries.map((item) => (
                <Receipt key={item.id} delivery={item} />
              ))}
            </div>
          </>
        )}
        {status === "running" && <Preview turn={turn} />}
        {(status === "failed" || status === "cancelled") && (
          <div className="interrupted" role="status">
            <span>
              {turn.error ?? (request.project ? "已停止。请在 Codex 中核对项目改动。" : "已停止回复")}
            </span>
            {!request.project && (
              <button type="button" className="quiet" disabled={busy} onClick={retry}>
                <RefreshCw size={14} />
                重新发送
              </button>
            )}
          </div>
        )}
      </div>
    </article>
  )
}

export function Transcript({
  turns,
  retry,
  deliver,
  busy,
}: {
  turns: Exchange[]
  retry: (turn: Exchange) => void
  deliver: (turn: Exchange) => void
  busy: boolean
}) {
  return (
    <Timeline>
      {turns.map((turn) => (
        <Reply
          turn={turn}
          key={turn.request.id}
          retry={() => retry(turn)}
          send={() => deliver(turn)}
          busy={busy}
        />
      ))}
    </Timeline>
  )
}

export function Timeline({ children }: { children: ReactNode }) {
  const viewport = useRef<HTMLDivElement>(null)
  const pinned = useRef(true)
  const reading = useReading()
  const holding = !!reading
  const [atEnd, setAtEnd] = useState(true)
  useLayoutEffect(() => {
    const el = viewport.current
    if (el && pinned.current && !holding) el.scrollTop = el.scrollHeight
  })
  useLayoutEffect(() => {
    const el = viewport.current
    if (!el) return
    const content = el.firstElementChild
    if (!content) return
    function follow() {
      if (el && pinned.current && !holding) el.scrollTop = el.scrollHeight
    }
    const observer = new ResizeObserver(follow)
    observer.observe(content)
    observer.observe(el)
    return () => observer.disconnect()
  }, [holding])

  function latest() {
    const el = viewport.current
    if (!el) return
    const first = reading?.arrivals[0]?.body
    reading?.finish()
    if (first?.isConnected) {
      pinned.current = false
      const message = first.closest("article") ?? first
      message.scrollIntoView({ block: "start" })
      return
    }
    pinned.current = true
    el.scrollTop = el.scrollHeight
    setAtEnd(true)
  }
  return (
    <div className={holding ? "history-wrap reading" : "history-wrap"}>
      <div
        ref={viewport}
        className="history"
        onScroll={(e) => {
          const el = e.currentTarget
          pinned.current = nearEnd(el)
          setAtEnd(pinned.current)
        }}
      >
        <div className="column transcript">{children}</div>
      </div>
      {reading ? (
        <div className="reading-nav">
          <button
            className="quiet"
            type="button"
            onClick={() => {
              pinned.current = false
              reading.back()
            }}
          >
            <ArrowLeft size={15} />
            返回原处
          </button>
          <button
            className="quiet"
            type="button"
            onClick={latest}
            aria-label={reading.arrivals.length ? undefined : "滚动到最新消息"}
            data-new={reading.arrivals.length > 0}
          >
            <span aria-live="polite">
              {reading.arrivals.length ? `${reading.arrivals.length} 条新回复` : "最新消息"}
            </span>
            <ArrowDown size={15} />
          </button>
        </div>
      ) : (
        !atEnd && (
          <button type="button" className="icon to-end" aria-label="滚动到最新消息" onClick={latest}>
            <ArrowDown size={18} />
          </button>
        )
      )}
    </div>
  )
}
