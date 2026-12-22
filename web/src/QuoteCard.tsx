import { useLayoutEffect, useRef } from "react"
import type { Reference } from "./discussionState"
import { statusLabels } from "./points"
import { Icon, nameOf } from "./ui"

export type Opened = { keys: string[]; mark: HTMLElement; keyboard: boolean }

// One floating card for the reader. It answers "why is this highlighted":
// the conclusions that cite these words and a way back to each of them.
export function QuoteCard({
  opened,
  citations,
  close,
  open,
}: {
  opened?: Opened
  citations?: Map<string, Reference>
  close: () => void
  open: (reference: Reference) => void
}) {
  const card = useRef<HTMLDivElement>(null)
  const seen = new Set<string>()
  const references = (opened?.keys ?? []).flatMap((key) => {
    const reference = citations?.get(key)
    if (!reference || seen.has(reference.point)) return []
    seen.add(reference.point)
    return [reference]
  })
  const first = references[0]
  useLayoutEffect(() => {
    const panel = card.current
    if (!opened || !panel) return
    const { mark } = opened
    if (!panel.matches(":popover-open")) panel.showPopover()
    function position() {
      if (!panel) return
      const rects = mark.getClientRects()
      const box = rects[rects.length - 1] ?? mark.getBoundingClientRect()
      const gap = 8
      const height = panel.offsetHeight
      const below = box.bottom + gap
      const y = below + height <= window.innerHeight - gap ? below : box.top - height - gap
      const x = Math.min(window.innerWidth - panel.offsetWidth - gap, Math.max(gap, box.left))
      panel.style.left = `${Math.max(gap, x)}px`
      panel.style.top = `${Math.max(gap, y)}px`
      panel.style.visibility = "visible"
    }
    position()
    if (opened.keyboard) panel.querySelector<HTMLElement>("button")?.focus()
    const dismiss = (event: Event) => {
      if (!(event.target instanceof Node && panel.contains(event.target))) panel.hidePopover()
    }
    window.addEventListener("resize", position)
    window.addEventListener("scroll", dismiss, true)
    return () => {
      window.removeEventListener("resize", position)
      window.removeEventListener("scroll", dismiss, true)
      panel.style.removeProperty("visibility")
    }
  }, [opened])
  if (!opened || !first) return null
  return (
    <div
      ref={card}
      popover="auto"
      role="dialog"
      aria-label={`引用 ${nameOf(first.agent)} 这句原话的结论`}
      className="quote-card"
      onToggle={(event) => {
        if (event.newState !== "closed") return
        if (card.current?.contains(document.activeElement) && opened.mark.isConnected)
          opened.mark.focus({ preventScroll: true })
        close()
      }}
    >
      {references.map((reference) => (
        <section key={reference.point} className="quote-claim" data-status={reference.status}>
          <header>
            <span>第 {reference.round} 轮总结</span>
            <b>{statusLabels[reference.status]}</b>
          </header>
          <p>{reference.claim}</p>
          {reference.reason && (
            <p className="reason">
              <span>{reference.reason.label}</span>
              {reference.reason.text}
            </p>
          )}
          <button
            type="button"
            onClick={() => {
              card.current?.hidePopover()
              open(reference)
            }}
          >
            查看结论
            <Icon name="right" size={14} />
          </button>
        </section>
      ))}
      <footer>引文只标明出处，结论由 Codex 归纳。</footer>
    </div>
  )
}
