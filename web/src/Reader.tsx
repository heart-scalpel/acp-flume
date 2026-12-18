import { ArrowUpLeft, Eye, EyeOff, Highlighter, X } from "lucide-react"
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react"
import type { Tone } from "./highlights"
import { AgentIcon, nameOf, timeOf, useMedia } from "./ui"

export type Source = {
  id: string
  agent: string
  when: number
  round?: number
  summary?: boolean
  previous?: boolean
}

type Excerpt = Source & {
  key: string
  tone: Tone
  text: string
  marks: HTMLElement[]
  lead: boolean
}

const labels = { point: "要点", difference: "分歧", risk: "风险" }
const tones: Tone[] = ["point", "difference", "risk"]

// A mark can have several inline fragments. Keep their actual DOM targets for
// the lifetime of the rendered answer; never persist text or search the page.
function excerpts(body: HTMLElement, source: Source) {
  const groups = new Map<string, Excerpt>()
  for (const node of body.querySelectorAll<HTMLElement>("mark[data-pick]")) {
    const { pick, tone } = node.dataset
    if (!pick || (tone !== "point" && tone !== "difference" && tone !== "risk")) continue
    const entry: Excerpt = groups.get(pick) ?? {
      ...source,
      key: `${source.id}/${pick}`,
      tone,
      text: "",
      marks: [],
      lead: !!source.summary && !source.previous && pick === "0",
    }
    entry.marks.push(node)
    entry.text += node.textContent
    groups.set(pick, entry)
  }
  return [...groups.values()]
}

type Registered = { id: string; body: HTMLElement; when: number; picks: Excerpt[] }
type Register = (body: HTMLElement, source: Source) => () => void
export const RegisterAnswer = createContext<Register | null>(null)
const Controls = createContext<{
  open: boolean
  count: number
  toggle: () => void
  reading?: { back: () => void; finish: () => void; arrivals: Registered[] }
} | null>(null)

export function HighlightToggle() {
  const panel = useContext(Controls)
  if (!panel) return null
  return (
    <button
      type="button"
      className="outline-toggle"
      aria-label="重点摘录"
      aria-expanded={panel.open}
      onClick={panel.toggle}
    >
      <Highlighter size={15} aria-hidden="true" />
      重点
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

function Passage({ item, active, jump }: { item: Excerpt; active: boolean; jump: (item: Excerpt) => void }) {
  return (
    <button
      type="button"
      className={item.lead ? "excerpt lead" : "excerpt"}
      data-tone={item.tone}
      aria-current={active ? "true" : undefined}
      title={item.lead ? "回看 Codex 综合原文" : "定位到原句"}
      onClick={() => jump(item)}
    >
      <span className="excerpt-source">
        <AgentIcon agent={item.agent} size={14} />
        <b>{item.lead ? "本轮结论" : nameOf(item.agent)}</b>
        {item.round && <span>第 {item.round} 轮</span>}
        {item.previous ? <span>此前要求</span> : <time>{timeOf.format(item.when)}</time>}
        {!item.lead && <span className="tone-label">{labels[item.tone]}</span>}
        <ArrowUpLeft size={15} aria-hidden="true" />
      </span>
      <span className="excerpt-text">{item.text}</span>
    </button>
  )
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
      aria-label="重点摘录"
      onCancel={close}
      onPointerDown={(event) => {
        if (event.target === event.currentTarget) close()
      }}
    >
      {children}
    </dialog>
  )
}

function locate(item: Excerpt) {
  const first = item.marks[0]
  if (!first?.isConnected) return
  first.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" })
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return
  for (const mark of item.marks) {
    mark.animate([{ backgroundColor: "var(--ink-focus)" }, { backgroundColor: "transparent" }], {
      duration: 1900,
      easing: "ease-in",
    })
  }
}

export function Reader({ children }: { children: ReactNode }) {
  const wide = useMedia("(min-width: 1200px)")
  const [expanded, setExpanded] = useState<boolean>()
  const [sheet, setSheet] = useState(false)
  const [visible, setVisible] = useState(true)
  const [filter, setFilter] = useState<Tone | "all">("all")
  const [registered, setRegistered] = useState<Registered[]>([])
  const items = useMemo(
    () => registered.flatMap((answer) => answer.picks).sort((a, b) => b.when - a.when),
    [registered],
  )
  const [visit, setVisit] = useState<{ key: string; restore: () => void; seen: Set<string> }>()
  const active = visit?.key
  const register = useCallback<Register>((body, source) => {
    const answer = { id: source.id, when: source.when, body, picks: excerpts(body, source) }
    setRegistered((before) => [...before, answer])
    return () => setRegistered((before) => before.filter((item) => item !== answer))
  }, [])
  const open = wide ? (expanded ?? items.length > 0) : sheet
  const toggle = () => (wide ? setExpanded(!open) : setSheet(!open))
  const lead = items.find((item) => item.lead)
  const rest = items.filter((item) => item !== lead)
  const filtered = rest.filter((item) => filter === "all" || item.tone === filter)

  function jump(item: Excerpt) {
    const viewport = item.marks[0]?.closest<HTMLElement>(".history")
    if (!viewport) return
    const origin = visit ?? {
      restore: bookmark(viewport),
      seen: new Set(registered.map((answer) => answer.id)),
    }
    setVisit({ ...origin, key: item.key })
    setSheet(false)
    locate(item)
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
    <aside className="reading-panel" aria-label="重点摘录">
      <div className="reading-head">
        <h2>
          <Highlighter size={17} aria-hidden="true" />
          重点摘录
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
        <button type="button" className="icon" aria-label="收起重点" onClick={toggle}>
          <X size={17} />
        </button>
      </div>
      {lead && <Passage item={lead} active={active === lead.key} jump={jump} />}
      {rest.length > 0 && (
        <fieldset className="tone-filters" aria-label="筛选过程原句">
          <button type="button" aria-pressed={filter === "all"} onClick={() => setFilter("all")}>
            全部
          </button>
          {tones.map((tone) => (
            <button
              type="button"
              key={tone}
              data-tone={tone}
              aria-pressed={filter === tone}
              disabled={!rest.some((item) => item.tone === tone)}
              onClick={() => setFilter(tone)}
            >
              {labels[tone]}
            </button>
          ))}
        </fieldset>
      )}
      <div className="reading-list" key={filter}>
        {filtered.map((item) => (
          <Passage item={item} key={item.key} active={active === item.key} jump={jump} />
        ))}
        {!items.length && <p>还没有重点。回复完成后，有具体内容的原句会出现在这里。</p>}
        {rest.length > 0 && !filtered.length && <p>当前没有这类原句，点「全部」查看其余内容。</p>}
      </div>
      <p className="reading-hint">
        <ArrowUpLeft size={14} aria-hidden="true" />
        自动摘取原句 · 点击回看上下文
      </p>
    </aside>
  )
  return (
    <RegisterAnswer.Provider value={register}>
      <Controls.Provider
        value={{
          open,
          count: items.length,
          toggle,
          reading: active ? { back, finish, arrivals } : undefined,
        }}
      >
        <main className={visible ? undefined : "unmarked"}>{children}</main>
      </Controls.Provider>
      {wide ? panel : open && <Sheet close={toggle}>{panel}</Sheet>}
    </RegisterAnswer.Provider>
  )
}
