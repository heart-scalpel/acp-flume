import {
  type ButtonHTMLAttributes,
  type PointerEvent,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from "react"
import type { Agent } from "./contract"
import { type Glyph, paths } from "./glyphs"
import { letterforms, lockupWidth, symbolPath } from "./identity"

const identities = new Map([
  ["claude", { name: "Claude", src: "/claude-color.svg" }],
  ["agy", { name: "Antigravity", src: "/antigravity-color.svg" }],
  ["codex", { name: "Codex", src: "/codex-color.svg" }],
])

export function nameOf(agent: string) {
  if (agent === "reviewers") return "全体助手"
  if (agent === "all") return "新一轮"
  if (agent === "none") return "仅发布"
  return identities.get(agent)?.name ?? agent
}

export function modeOf(agent: Agent) {
  if (agent.preset) return `${agent.preset.model_name} · ${agent.preset.reasoning_effort}`
  if (agent.model) return agent.model
  const mode = agent.isolated_mode ?? agent.mode
  return mode === "read-only" ? "只读模式" : mode === "plan" ? "规划模式" : (mode ?? "默认模式")
}

export const timeOf = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
})
const dateOf = new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric" })
export function age(stamp: number) {
  const today = new Date()
  const value = new Date(stamp)
  if (value.toDateString() === today.toDateString()) return timeOf.format(value)
  today.setDate(today.getDate() - 1)
  return today.toDateString() === value.toDateString() ? "昨天" : dateOf.format(value)
}

export function Logo() {
  return (
    <svg
      className="lockup"
      viewBox={`0 0 ${lockupWidth} 40`}
      role="img"
      aria-label="Vennsay"
      fill="currentColor"
      fillRule="evenodd"
    >
      <title>Vennsay</title>
      <path d={symbolPath} />
      {letterforms.map(([x, d]) => (
        <path key={x} transform={`translate(${x} 0)`} d={d} />
      ))}
    </svg>
  )
}
export function Icon({ name, size = 18 }: { name: Glyph; size?: number }) {
  const [line, fill] = paths[name]
  return (
    <svg
      className="ic"
      viewBox="0 0 24 24"
      aria-hidden="true"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {line && <path d={line} />}
      {fill && <path d={fill} fill="currentColor" stroke="none" />}
    </svg>
  )
}
type ToolProps = ButtonHTMLAttributes<HTMLButtonElement> & { name: Glyph; label: string; size?: number }
export function Tool({ name, label, size, className = "", ...props }: ToolProps) {
  return (
    <button type="button" aria-label={label} title={label} className={`tool ${className}`} {...props}>
      <Icon name={name} size={size} />
    </button>
  )
}
export function AgentIcon({ agent, size = 25 }: { agent: string; size?: number }) {
  const badge = identities.get(agent)
  return badge ? (
    <img className="agent-logo" src={badge.src} alt="" width={size} height={size} draggable={false} />
  ) : (
    <Icon name="assistant" size={size} />
  )
}

export function Modal({
  title,
  children,
  close,
  kind = "",
}: {
  title: string
  children: ReactNode
  close: () => void
  kind?: string
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const id = useId()
  const down = useRef(false)
  useEffect(() => {
    const node = dialog.current
    if (!node) return
    const previous = document.activeElement
    node.showModal()
    node.querySelector<HTMLElement>("[data-focus]")?.focus({ preventScroll: true })
    return () => {
      node.close()
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true })
    }
  }, [])
  function outside(e: PointerEvent<HTMLDialogElement>) {
    const rect = e.currentTarget.getBoundingClientRect()
    return e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom
  }
  return (
    <dialog
      className={kind}
      ref={dialog}
      aria-labelledby={id}
      onCancel={(e) => {
        e.preventDefault()
        close()
      }}
      onPointerDown={(e) => {
        down.current = outside(e)
      }}
      onPointerUp={(e) => {
        if (down.current && outside(e)) close()
      }}
    >
      <div className="dialog-bar">
        <h2 id={id}>{title}</h2>
        <Tool name="close" label="关闭" onClick={close} />
      </div>
      {children}
    </dialog>
  )
}

export function useCopy(text: string, label = "复制回复") {
  const [feedback, setFeedback] = useState("")
  useEffect(() => {
    if (!feedback) return
    const timer = setTimeout(() => setFeedback(""), 1700)
    return () => clearTimeout(timer)
  }, [feedback])
  return {
    feedback,
    label: feedback || label,
    copy: async () => {
      try {
        await navigator.clipboard.writeText(text)
        setFeedback("已复制")
      } catch (error) {
        console.warn("Clipboard unavailable", error instanceof Error ? error.name : "unknown")
        setFeedback("未能复制")
      }
    },
  }
}
export function CopyButton({ text, label }: { text: string; label: string }) {
  const state = useCopy(text, label)
  return (
    <Tool
      label={state.label}
      name={state.feedback === "已复制" ? "check" : "copy"}
      size={15}
      onClick={state.copy}
    />
  )
}

export function Retry({
  message,
  retry,
  disabled,
}: {
  message: string
  retry: () => void
  disabled?: boolean
}) {
  return (
    <div className="failure" role="alert">
      <span>{message}</span>
      <button type="button" className="secondary" disabled={disabled} onClick={retry}>
        <Icon name="retry" size={15} />
        重试
      </button>
    </div>
  )
}
export function Loading({ compact = false }: { compact?: boolean }) {
  return (
    <div className={compact ? "loading compact" : "loading"} role="status" aria-label="正在加载会话">
      <div />
      <div />
      <div />
    </div>
  )
}
