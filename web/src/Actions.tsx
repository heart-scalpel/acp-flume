import { type MouseEvent, type ReactNode, useId, useLayoutEffect, useRef, useState } from "react"
import type { Glyph } from "./glyphs"
import { Icon, Tool } from "./ui"

export type Action = {
  label: string
  icon: Glyph
  run: () => void
  pressed?: boolean
  disabled?: boolean
}

export function preserveSelection(event: MouseEvent<HTMLButtonElement>) {
  if (window.getSelection()?.type === "Range") event.preventDefault()
}

// Keep an answer's actions inside the viewport, including when the editor has
// been resized by the on-screen keyboard. Native popovers handle Escape and
// outside clicks, and are not clipped by the scrolling transcript.
export function Actions({
  label,
  items,
  note,
  disabled,
}: {
  label: string
  items: Action[]
  note?: ReactNode
  disabled?: boolean
}) {
  const id = useId()
  const anchor = useRef<HTMLDivElement>(null)
  const menu = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  useLayoutEffect(() => {
    const panel = menu.current
    const parent = anchor.current
    if (!open || !panel || !parent) return
    function position() {
      if (!panel || !parent) return
      const bounds = parent.getBoundingClientRect()
      const gap = 8
      const height = panel.offsetHeight
      const top = bounds.top - height - gap
      const y = top >= gap ? top : Math.min(window.innerHeight - height - gap, bounds.bottom + gap)
      panel.style.left = `${Math.max(gap, Math.min(window.innerWidth - gap, bounds.right) - panel.offsetWidth)}px`
      panel.style.top = `${Math.max(gap, y)}px`
      panel.style.visibility = "visible"
    }
    position()
    const observer = new ResizeObserver(position)
    observer.observe(panel)
    window.addEventListener("resize", position)
    const dismiss = (event: Event) => {
      if (event.target !== panel) panel.hidePopover()
    }
    window.addEventListener("scroll", dismiss, true)
    return () => {
      observer.disconnect()
      window.removeEventListener("resize", position)
      window.removeEventListener("scroll", dismiss, true)
      panel.style.removeProperty("visibility")
    }
  }, [open])
  return (
    <div ref={anchor} className="more-actions">
      <Tool
        label={label}
        name="more"
        popoverTarget={id}
        disabled={disabled}
        aria-expanded={open}
        onMouseDown={preserveSelection}
      />
      <div
        popover="auto"
        id={id}
        ref={menu}
        className="action-menu"
        onToggle={(event) => setOpen(event.currentTarget.matches(":popover-open"))}
      >
        {items.map((item) => (
          <button
            key={item.label}
            type="button"
            disabled={item.disabled}
            aria-pressed={item.pressed}
            onMouseDown={preserveSelection}
            onClick={() => {
              menu.current?.hidePopover()
              item.run()
            }}
          >
            <Icon name={item.icon} size={16} />
            <span>{item.label}</span>
            {item.pressed && <Icon name="check" size={15} />}
          </button>
        ))}
        {note && <div className="action-note">{note}</div>}
      </div>
    </div>
  )
}
