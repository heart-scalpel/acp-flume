import {
  createContext,
  type ReactNode,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react"
import type { Reference } from "./discussionState"
import { type Anchor, statusLabels } from "./points"
import { type Opened, QuoteCard } from "./QuoteCard"
import { Icon, nameOf, Tool } from "./ui"

/** `point` locates one conclusion inside the answer, `anchor` one quote. */
export type Target = { answer: string; label: string; anchor?: Anchor; point?: string }
type Visit = { target: Target; seen: Set<string>; restore: () => void }
const Reading = createContext<{
  active?: Target
  highlights?: Map<string, Anchor[]>
  follow: (target: Target) => void
  finish: () => void
} | null>(null)

export function citationTarget(reference: Reference): Target {
  return {
    answer: reference.answer,
    anchor: { key: reference.key, quote: reference.quote },
    label: `${nameOf(reference.agent)} 的原话`,
  }
}

export function useReading() {
  const controls = useContext(Reading)
  if (!controls) throw new Error("阅读操作需要讨论视图")
  return controls
}
function nearEnd(el: HTMLElement) {
  return el.scrollHeight - el.scrollTop - el.clientHeight < 64
}

// Remember a visible paragraph as well as the scroll offset. New answers may
// be inserted before the synthesis while the reader is checking its source.
function bookmark(view: HTMLElement) {
  const bounds = view.getBoundingClientRect()
  const top = view.scrollTop
  const focused = document.activeElement
  const blocks = Array.from(view.querySelectorAll(".question,.byline,.prose > *,.claim"))
  if (nearEnd(view)) blocks.reverse()
  const anchor = blocks.find((node) => {
    const box = node.getBoundingClientRect()
    return box.bottom > bounds.top && box.top < bounds.bottom
  })
  const offset = anchor ? anchor.getBoundingClientRect().top - bounds.top : 0
  return () => {
    if (anchor?.isConnected)
      view.scrollTop += anchor.getBoundingClientRect().top - view.getBoundingClientRect().top - offset
    else view.scrollTop = top
    if (focused instanceof HTMLElement && focused.isConnected) focused.focus({ preventScroll: true })
  }
}
function answer(view: HTMLElement, id: string) {
  return view.querySelector<HTMLElement>(`[data-answer="${CSS.escape(id)}"]`)
}
export function Reader({
  children,
  footer,
  completed,
  highlights,
  citations,
  summary,
  bar,
}: {
  children: ReactNode
  footer: ReactNode
  completed: string[]
  highlights?: Map<string, Anchor[]>
  citations?: Map<string, Reference>
  summary?: ReactNode
  bar: (views?: ReactNode) => ReactNode
}) {
  const viewport = useRef<HTMLDivElement>(null)
  const summaryButton = useRef<HTMLButtonElement>(null)
  const [overview, setOverview] = useState(false)
  const [highlight, setHighlight] = useState(true)
  const pinned = useRef(true)
  const restore = useRef<(() => void) | null>(null)
  const [visit, setVisit] = useState<Visit>()
  const [missing, setMissing] = useState(false)
  const [atEnd, setAtEnd] = useState(true)
  const [opened, setOpened] = useState<Opened>()
  const reviewing = overview && !visit
  const arrivals = visit ? completed.filter((id) => !visit.seen.has(id)) : []
  function follow(target: Target) {
    const view = viewport.current
    if (!view) return
    setMissing(false)
    setVisit({ target, seen: visit?.seen ?? new Set(completed), restore: visit?.restore ?? bookmark(view) })
  }
  // Highlights are plain text until asked: a click or Enter on one shows the
  // conclusions that cite it. Selecting text to quote it never opens the card.
  useEffect(() => {
    const view = viewport.current
    if (!view) return
    function inspect(event: MouseEvent | KeyboardEvent) {
      if (!(event.target instanceof Element)) return
      const mark = event.target.closest<HTMLElement>(".prose mark[data-quote]")
      if (!mark) return
      const keyboard = event instanceof KeyboardEvent
      if (keyboard && event.key !== "Enter" && event.key !== " ") return
      if (!keyboard && window.getSelection()?.type === "Range") return
      const keys = (mark.dataset.quote ?? "").split(" ").filter((key) => citations?.has(key))
      if (!keys.length) return
      event.preventDefault()
      setOpened({ keys, mark, keyboard })
    }
    view.addEventListener("click", inspect)
    view.addEventListener("keydown", inspect)
    return () => {
      view.removeEventListener("click", inspect)
      view.removeEventListener("keydown", inspect)
    }
  }, [citations])
  const reference = visit?.target.anchor && citations?.get(visit.target.anchor.key)
  const trail = reference?.trail ?? []
  const step = reference ? trail.indexOf(reference.key) : -1
  function move(by: number) {
    const next = citations?.get(trail[(step + by + trail.length) % trail.length] ?? "")
    if (next) follow(citationTarget(next))
  }
  function back() {
    restore.current = visit?.restore ?? null
    pinned.current = false
    setVisit(undefined)
  }
  function finish() {
    setVisit(undefined)
    setOverview(false)
  }
  function latest() {
    const view = viewport.current
    if (!view) return
    const first = arrivals[0]
    const target = first && answer(view, first)
    finish()
    if (target) {
      pinned.current = false
      target.scrollIntoView({ block: "start" })
    } else {
      pinned.current = true
      view.scrollTop = view.scrollHeight
      setAtEnd(true)
    }
  }
  useEffect(() => {
    if (!visit && !overview) return
    const exitReading = (event: KeyboardEvent) => {
      if (
        event.key === "Escape" &&
        !event.defaultPrevented &&
        !document.querySelector("dialog[open],:popover-open")
      ) {
        if (visit) {
          restore.current = visit.restore
          pinned.current = false
          setVisit(undefined)
        } else {
          setOverview(false)
          summaryButton.current?.focus()
        }
      }
    }
    document.addEventListener("keydown", exitReading)
    return () => document.removeEventListener("keydown", exitReading)
  }, [visit, overview])
  useLayoutEffect(() => {
    const view = viewport.current
    if (!view) return
    if (visit) {
      const { anchor, point, answer: id } = visit.target
      const block = answer(view, id)
      const target = anchor
        ? block?.querySelector(`.prose mark[data-quote~="${CSS.escape(anchor.key)}"]`)
        : point
          ? block?.querySelector(`[data-point="${CSS.escape(point)}"]`)
          : block
      if (!target) {
        setMissing(true)
        return
      }
      if (overview) block?.focus({ preventScroll: true })
      target.scrollIntoView({
        block: anchor || point ? "center" : "start",
        inline: "nearest",
        behavior: "instant",
      })
    } else if (restore.current) {
      restore.current()
      restore.current = null
      pinned.current = nearEnd(view)
      setAtEnd(pinned.current)
    }
  }, [visit, overview])
  useLayoutEffect(() => {
    const view = viewport.current
    if (!view || visit) return
    function stick() {
      if (view && pinned.current) view.scrollTop = view.scrollHeight
    }
    stick()
    const observer = new ResizeObserver(stick)
    observer.observe(view)
    if (view.firstElementChild) observer.observe(view.firstElementChild)
    return () => observer.disconnect()
  }, [visit])

  return (
    <Reading.Provider
      value={{ active: visit?.target, highlights: highlight ? highlights : undefined, follow, finish }}
    >
      <main className="discussion">
        {bar(
          summary && (
            <>
              <fieldset className="view-switch" aria-label="阅读视图">
                <button type="button" aria-pressed={!reviewing} onClick={finish}>
                  <Icon name="discuss" size={16} />
                  讨论
                </button>
                <button
                  type="button"
                  ref={summaryButton}
                  aria-pressed={reviewing}
                  onClick={() => {
                    if (visit) back()
                    setOverview(true)
                  }}
                >
                  <Icon name="note" size={16} />
                  总结
                </button>
              </fieldset>
              {!reviewing && !!highlights?.size && (
                <button
                  type="button"
                  aria-label="标出引文"
                  title="在讨论中标出总结引用的原话"
                  aria-pressed={highlight}
                  className="highlight-switch"
                  onClick={() => setHighlight(!highlight)}
                >
                  <span>
                    <span className="highlight-verb">标出</span>引文
                  </span>
                  <span className="switch-track" aria-hidden="true" />
                </button>
              )}
            </>
          ),
        )}
        <div className="reading-stack">
          <div className="thread-page" inert={reviewing}>
            <div
              className="reader"
              ref={viewport}
              onScroll={(event) => {
                pinned.current = nearEnd(event.currentTarget)
                setAtEnd(pinned.current)
              }}
            >
              <div className="column">{children}</div>
            </div>
            <footer className="dock">
              {visit ? (
                <div className="restore" role="status">
                  {missing ? (
                    <span>未找到对应原话</span>
                  ) : reference ? (
                    <span className="restore-claim" title={reference.claim}>
                      <b data-status={reference.status}>
                        {reference.reason?.label ?? statusLabels[reference.status]}
                      </b>
                      {reference.claim}
                    </span>
                  ) : (
                    <span>{visit.target.label}</span>
                  )}
                  {!missing && trail.length > 1 && (
                    <span className="trail">
                      <Tool name="up" label="上一处原话" size={15} onClick={() => move(-1)} />
                      <span>
                        {nameOf(reference?.agent ?? "")} {step + 1}/{trail.length}
                      </span>
                      <Tool name="down" label="下一处原话" size={15} onClick={() => move(1)} />
                    </span>
                  )}
                  {arrivals.length > 0 && (
                    <button type="button" onClick={latest}>
                      {arrivals.length} 条新回复
                    </button>
                  )}
                  <button type="button" onClick={back}>
                    <Icon name="restore" size={15} />
                    {overview ? "回到总结" : visit.target.point ? "回到原文" : "回到结论"}
                  </button>
                </div>
              ) : (
                !atEnd && <Tool name="latest" label="滚动到最新消息" className="to-end" onClick={latest} />
              )}
              {footer}
            </footer>
          </div>
          <QuoteCard
            opened={opened}
            citations={citations}
            close={() => setOpened(undefined)}
            open={(found) =>
              follow({ answer: found.summary, point: found.point, label: `第 ${found.round} 轮结论` })
            }
          />
          {overview && (
            <section className="summary-reader" aria-label="讨论总结" inert={!reviewing}>
              {summary}
            </section>
          )}
        </div>
      </main>
    </Reading.Provider>
  )
}
