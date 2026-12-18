import { Asterisk, Bot, Check, Copy, Orbit, RefreshCw, SquareTerminal, X } from "lucide-react"
import { type ReactNode, useEffect, useId, useRef, useState } from "react"
import type { Agent } from "./contract"

const names: Record<string, string> = { claude: "Claude", agy: "agy", codex: "Codex" }

export function useMedia(condition: string) {
  const [matches, set] = useState(() => matchMedia(condition).matches)
  useEffect(() => {
    const query = matchMedia(condition)
    const change = () => set(query.matches)
    change()
    query.addEventListener("change", change)
    return () => query.removeEventListener("change", change)
  }, [condition])
  return matches
}

export function nameOf(agent: string) {
  return Object.hasOwn(names, agent) ? (names[agent] ?? agent) : agent
}

export function modeOf(agent: Agent) {
  if (agent.model) return agent.model
  const mode = agent.isolated_mode ?? agent.mode
  if (mode === "read-only") return "只读模式"
  if (mode === "plan") return "规划模式"
  return mode ?? "默认模式"
}

export function AgentIcon({ agent, size = 20 }: { agent: string; size?: number }) {
  const Icon =
    agent === "claude" ? Asterisk : agent === "agy" ? Orbit : agent === "codex" ? SquareTerminal : Bot
  return (
    <Icon
      aria-hidden="true"
      size={agent === "claude" ? size * 1.25 : size}
      strokeWidth={agent === "claude" ? 2.6 : 1.8}
    />
  )
}

export const timeOf = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
})
export const dateOf = new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric" })

export function Modal({ title, children, close }: { title: string; children: ReactNode; close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  useEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])
  return (
    <dialog ref={ref} aria-labelledby={id} onCancel={close}>
      <div className="dialog-head">
        <h2 id={id}>{title}</h2>
        <button type="button" className="icon" onClick={close} aria-label="关闭">
          <X size={18} />
        </button>
      </div>
      {children}
    </dialog>
  )
}

export function CopyButton({ text, label = "复制回复" }: { text: string; label?: string }) {
  const [state, setState] = useState<"done" | "error" | null>(null)
  useEffect(() => {
    if (!state) return
    const timer = setTimeout(() => setState(null), 1800)
    return () => clearTimeout(timer)
  }, [state])
  const caption = state === "done" ? "已复制" : state === "error" ? "未能复制" : label
  return (
    <button
      type="button"
      className="quiet small"
      title={caption}
      aria-label={caption}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text)
          setState("done")
        } catch (error) {
          console.warn("Clipboard unavailable", error instanceof Error ? error.name : "unknown")
          setState("error")
        }
      }}
    >
      {state === "done" ? <Check size={15} /> : <Copy size={15} />}
      <span aria-live="polite">{state ? caption : "复制"}</span>
    </button>
  )
}

export function Retry({ message, retry }: { message: string; retry: () => void }) {
  return (
    <div className="retry" role="alert">
      <span>{message}</span>
      <button type="button" className="quiet" onClick={retry}>
        <RefreshCw size={14} />
        重试
      </button>
    </div>
  )
}

export function Loading({ compact = false }: { compact?: boolean }) {
  return (
    <div className={compact ? "skeleton compact" : "skeleton"} role="status" aria-label="加载中">
      <span />
      <span />
      <span />
    </div>
  )
}
