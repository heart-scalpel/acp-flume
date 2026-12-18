import { ArrowUpLeft, Eye, EyeOff, ListChecks, X } from "lucide-react"
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useLayoutEffect,
  useRef,
  useState,
} from "react"
import { type Status, statusLabels } from "./points"
import { AgentIcon, nameOf, timeOf, useMedia } from "./ui"

export type Source = { id: string; when: number }

export type Citation = { key: string; agent: string; quote: string; answer?: string }
export type Finding = { key: string; status: Status; claim: string; citations: Citation[] }
/** The latest synthesis of a topic. findings is null when it has no 结论要点 section. */
export type Brief = {
  pending: boolean
  summary?: { id: string; round: number; when: number }
  findings: Finding[] | null
  newer?: { id: string; when: number }
}

type Registered = Source & { body: HTMLElement }
type Register = (body: HTMLElement, source: Source) => () => void
export const RegisterAnswer = createContext<Register | null>(null)
const PublishBrief = createContext<((brief: Brief | undefined) => void) | null>(null)
const Controls = createContext<{
  open: boolean
  count: number
  toggle: () => void
  reading?: { back: () => void; finish: () => void; arrivals: Registered[] }
} | null>(null)

export function usePublishBrief(brief: Brief | undefined) {
  const publish = useContext(PublishBrief)
  const serialized = JSON.stringify(brief ?? null)
  useLayoutEffect(() => {
    publish?.(JSON.parse(serialized) ?? undefined)
    return () => publish?.(undefined)
  }, [publish, serialized])
}

export function HighlightToggle() {
  const panel = useContext(Controls)
  if (!panel) return null
  return (
    <button
      type="button"
      className="outline-toggle"
      aria-label="结论要点"
      aria-expanded={panel.open}
      onClick={panel.toggle}
    >
      <ListChecks size={15} aria-hidden="true" />
      结论
      {panel.count > 0 && <span>{panel.count}</span>}
    </button>
  )
}

export function useReading() {
  return useContext(Controls)?.reading
}

export function nearEnd(viewport: HTMLElement) {
  return viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight < 72
}

// Remember the actual paragraph and its offset. New replies, line wrapping or
// a resized composer can change the pixel offset of the original message.
function bookmark(viewport: HTMLElement) {
  const bounds = viewport.getBoundingClientRect()
  const top = viewport.scrollTop
  const blocks = Array.from(viewport.querySelectorAll(".question, .answer-head, .prose > *"))
  // At the end the reader is looking at the last answer. A delayed message
  // can be inserted above it while the earlier source is on screen.
  if (nearEnd(viewport)) blocks.reverse()
  const anchor = blocks.find((node) => {
    const box = node.getBoundingClientRect()
    return box.bottom > bounds.top && box.top < bounds.bottom
  })
  const offset = anchor ? anchor.getBoundingClientRect().top - bounds.top : 0
  return () => {
    if (anchor?.isConnected) {
      viewport.scrollTop += anchor.getBoundingClientRect().top - viewport.getBoundingClientRect().top - offset
    } else {
      viewport.scrollTop = top
    }
  }
}

type Target = { key: string; quote?: string; answer: string }

function targets({ quote, answer }: Target): HTMLElement[] {
  const marks = quote ? Array.from(document.querySelectorAll<HTMLElement>(`mark[data-quote="${quote}"]`)) : []
  const article = document.querySelector<HTMLElement>(`[data-answer="${answer}"]`)
  return marks.length ? marks : article ? [article] : []
}

function locate(nodes: HTMLElement[]) {
  const first = nodes[0]
  if (!first) return
  first.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" })
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return
  for (const node of nodes) {
    node.animate([{ backgroundColor: "var(--ink-focus)" }, { backgroundColor: "transparent" }], {
      duration: 1900,
      easing: "ease-in",
    })
  }
}

function Sheet({ close, children }: { close: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const el = dialog.current
    el?.showModal()
    return () => el?.close()
  }, [])
  return (
    <dialog
      className="reading-sheet"
      ref={dialog}
      aria-label="结论要点"
      onCancel={close}
      onPointerDown={(event) => {
        if (event.target === event.currentTarget) close()
      }}
    >
      {children}
    </dialog>
  )
}

function Findings({
  brief,
  active,
  jump,
}: {
  brief?: Brief
  active?: string
  jump: (target: Target) => void
}) {
  const summary = brief?.summary
  if (!summary) {
    return (
      <p className="reading-empty">
        {brief?.pending
          ? "Codex 正在综合，完成后这里会列出带原文引用的结论。"
          : "还没有综合。各方回复后，Codex 的结论会列在这里。"}
      </p>
    )
  }
  return (
    <>
      <button
        type="button"
        className="brief-source"
        aria-current={active === summary.id ? "true" : undefined}
        onClick={() => jump({ key: summary.id, answer: summary.id })}
      >
        <AgentIcon agent="codex" size={14} />
        <b>第 {summary.round} 轮综合</b>
        <time>{timeOf.format(summary.when)}</time>
        <ArrowUpLeft size={15} aria-hidden="true" />
      </button>
      {brief.newer && (
        <button
          type="button"
          className="brief-stale"
          aria-current={active === brief.newer.id ? "true" : undefined}
          onClick={() => brief.newer && jump({ key: brief.newer.id, answer: brief.newer.id })}
        >
          综合之后 Codex 在 {timeOf.format(brief.newer.when)} 又回答过，结论可能已经改变。点此查看。
        </button>
      )}
      {brief.pending && <p className="brief-pending">新一轮正在综合，以下仍是上一次的结论。</p>}
      {brief.findings === null ? (
        <p className="reading-empty">
          这次综合没有列出结论要点。点上方「第 {summary.round} 轮综合」阅读原文。
        </p>
      ) : (
        <ol className="reading-list">
          {brief.findings.map((finding) => (
            <li key={finding.key} className="finding" data-status={finding.status}>
              <span className="finding-status">{statusLabels[finding.status]}</span>
              <p className="finding-claim">{finding.claim}</p>
              {finding.citations.length === 0 && <small className="danger">没有附原文引用</small>}
              {finding.citations.map((citation) =>
                citation.answer ? (
                  <button
                    type="button"
                    key={citation.key}
                    className="citation"
                    aria-current={active === citation.key ? "true" : undefined}
                    title="定位到原文"
                    onClick={() =>
                      citation.answer &&
                      jump({ key: citation.key, quote: citation.key, answer: citation.answer })
                    }
                  >
                    <AgentIcon agent={citation.agent} size={13} />
                    <span>
                      <b>{nameOf(citation.agent)}</b>「{citation.quote.replaceAll("`", "")}」
                    </span>
                  </button>
                ) : (
                  <div key={citation.key} className="citation missing">
                    <AgentIcon agent={citation.agent} size={13} />
                    <span>
                      <b>{nameOf(citation.agent)}</b>「{citation.quote.replaceAll("`", "")}」
                      <small className="danger">原文中找不到这句</small>
                    </span>
                  </div>
                ),
              )}
            </li>
          ))}
        </ol>
      )}
    </>
  )
}

export function Reader({ children }: { children: ReactNode }) {
  const wide = useMedia("(min-width: 1200px)")
  const [expanded, setExpanded] = useState<boolean>()
  const [sheet, setSheet] = useState(false)
  const [visible, setVisible] = useState(true)
  const [brief, setBrief] = useState<Brief>()
  const [registered, setRegistered] = useState<Registered[]>([])
  const [visit, setVisit] = useState<{ key: string; restore: () => void; seen: Set<string> }>()
  const register = useCallback<Register>((body, source) => {
    // One entry per answer. A re-rendered answer replaces its previous body.
    const answer = { ...source, body }
    setRegistered((before) => [...before.filter((item) => item.id !== answer.id), answer])
    return () => setRegistered((before) => before.filter((item) => item !== answer))
  }, [])
  const count = brief?.findings?.length ?? 0
  const open = wide ? (expanded ?? !!brief?.summary) : sheet
  const toggle = () => (wide ? setExpanded(!open) : setSheet(!open))

  function jump(target: Target) {
    const nodes = targets(target)
    const viewport = nodes[0]?.closest<HTMLElement>(".history")
    if (!viewport) return
    // Count every answer already on the page, even one whose Markdown is still loading.
    const present = Array.from(
      viewport.querySelectorAll<HTMLElement>("[data-answer]"),
      (el) => el.dataset.answer,
    )
    const origin = visit ?? {
      restore: bookmark(viewport),
      seen: new Set([...registered.map((answer) => answer.id), ...present.filter((id) => id !== undefined)]),
    }
    setVisit({ ...origin, key: target.key })
    setSheet(false)
    locate(nodes)
  }

  function finish() {
    setVisit(undefined)
  }

  function back() {
    visit?.restore()
    finish()
  }

  const arrivals = visit
    ? registered.filter(({ id }) => !visit.seen.has(id)).sort((a, b) => a.when - b.when)
    : []

  const panel = open && (
    <aside className="reading-panel" aria-label="结论要点">
      <div className="reading-head">
        <h2>
          <ListChecks size={17} aria-hidden="true" />
          结论要点
        </h2>
        <button
          type="button"
          className="icon"
          aria-label="原文高亮"
          aria-pressed={visible}
          title={visible ? "隐藏原文高亮" : "显示原文高亮"}
          onClick={() => setVisible(!visible)}
        >
          {visible ? <Eye size={17} /> : <EyeOff size={17} />}
        </button>
        <button type="button" className="icon" aria-label="收起结论" onClick={toggle}>
          <X size={17} />
        </button>
      </div>
      <div className="reading-body">
        <Findings brief={brief} active={visit?.key} jump={jump} />
      </div>
      <p className="reading-hint">
        <ArrowUpLeft size={14} aria-hidden="true" />
        Codex 选出结论，Flume 逐字核对引用
      </p>
    </aside>
  )
  return (
    <RegisterAnswer.Provider value={register}>
      <PublishBrief.Provider value={setBrief}>
        <Controls.Provider
          value={{
            open,
            count,
            toggle,
            reading: visit ? { back, finish, arrivals } : undefined,
          }}
        >
          <main className={visible ? undefined : "unmarked"}>{children}</main>
        </Controls.Provider>
        {wide ? panel : open && <Sheet close={toggle}>{panel}</Sheet>}
      </PublishBrief.Provider>
    </RegisterAnswer.Provider>
  )
}
