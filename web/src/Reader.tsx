import {
  createContext,
  type ReactNode,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react"
import type { Anchor } from "./points"
import { Icon, Tool } from "./ui"

export type Target = { answer: string; label: string; anchor?: Anchor }
type Visit = { target: Target; seen: Set<string>; restore: () => void }
const Reading = createContext<{
  active?: Target
  highlights?: Map<string, Anchor[]>
  follow: (target: Target) => void
  finish: () => void
} | null>(null)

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
  summary,
  bar,
}: {
  children: ReactNode
  footer: ReactNode
  completed: string[]
  highlights?: Map<string, Anchor[]>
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
  const reviewing = overview && !visit
  const arrivals = visit ? completed.filter((id) => !visit.seen.has(id)) : []
  function follow(target: Target) {
    const view = viewport.current
    if (!view) return
    setMissing(false)
    setVisit({ target, seen: visit?.seen ?? new Set(completed), restore: visit?.restore ?? bookmark(view) })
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
      const { anchor, answer: id } = visit.target
      const block = answer(view, id)
      const target = anchor ? block?.querySelector(`mark[data-quote="${CSS.escape(anchor.key)}"]`) : block
      if (!target) {
        setMissing(true)
        return
      }
      if (overview) block?.focus({ preventScroll: true })
      target.scrollIntoView({ block: anchor ? "center" : "start", inline: "nearest", behavior: "instant" })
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
              {!!highlights?.size && (
                <button
                  type="button"
                  aria-label="原文高亮"
                  title="高亮总结引用的原话"
                  aria-pressed={highlight}
                  className="highlight-switch"
                  onClick={() => setHighlight(!highlight)}
                >
                  <Icon name="highlight" size={16} />
                  <span>原文高亮</span>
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
                  <span>{missing ? "未找到对应原话" : visit.target.label}</span>
                  {arrivals.length > 0 && (
                    <button type="button" onClick={latest}>
                      {arrivals.length} 条新回复
                    </button>
                  )}
                  <button type="button" onClick={back}>
                    <Icon name="restore" size={15} />
                    {overview ? "回到总结" : "回到结论"}
                  </button>
                </div>
              ) : (
                !atEnd && <Tool name="latest" label="滚动到最新消息" className="to-end" onClick={latest} />
              )}
              {footer}
            </footer>
          </div>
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
