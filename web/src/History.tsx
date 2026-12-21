import { useLayoutEffect, useRef, useState } from "react"
import type { Agent, Summary, TopicInfo, Workspace } from "./contract"
import { topicBusy, topicState } from "./discussionState"
import { Harnesses } from "./Levels"
import { AgentIcon, age, Icon, Logo, Modal, nameOf, Tool } from "./ui"

type Entry = Summary | TopicInfo
type Navigation = {
  current: string
  select: (id: string) => void
}
type ListProps = Navigation & { workspace: Workspace }

function recentEntries({ sessions, topics }: Workspace) {
  return [...sessions, ...topics].sort((a, b) => b.updated_at - a.updated_at)
}

function address(row: Entry) {
  return "members" in row ? `topic/${row.id}` : row.id
}

function attributes(row: Entry) {
  if ("members" in row)
    return {
      state: topicState(row),
      busy: topicBusy(row),
      problem: Boolean(row.error) || ["failed", "unknown", "empty"].includes(row.state),
    }
  return { state: nameOf(row.agent), busy: row.status === "running", problem: row.status === "failed" }
}

function EntryRow({
  row,
  current,
  select,
  chosen,
  point,
}: Navigation & { row: Entry; chosen?: boolean; point?: () => void }) {
  const id = address(row)
  const { state, busy, problem } = attributes(row)
  const group = "members" in row
  const participants = group ? row.members.map(nameOf).join("、") : state
  return (
    <button
      type="button"
      className="session-row"
      title={`${row.title} · ${participants}${group ? ` · ${state}` : ""}`}
      data-chosen={chosen}
      aria-current={id === current ? "page" : undefined}
      onPointerMove={point}
      onFocus={point}
      onClick={() => select(id)}
    >
      {group ? <Icon name="discuss" size={17} /> : <AgentIcon agent={row.agent} size={17} />}
      <span className="row-text">
        <span className="row-title">{row.title}</span>
        <span className="row-info">
          {group && "多人讨论 · "}
          <span className={problem && group ? "danger" : undefined}>{state}</span>
          {" · "}
          <time dateTime={new Date(row.updated_at).toISOString()}>{age(row.updated_at)}</time>
          {problem && !group && <span className="danger"> · 回复失败</span>}
        </span>
      </span>
      {busy && <span className="spinner" role="status" aria-label={group ? state : "正在回复"} />}
    </button>
  )
}

export function Recents({ workspace, compact, ...navigation }: ListProps & { compact: boolean }) {
  const list = useRef<HTMLDivElement>(null)
  const [expanded, expand] = useState(false)
  const entries = recentEntries(workspace)
  const { current } = navigation
  const limit = 5
  const truncate = compact && entries.length > limit
  useLayoutEffect(() => {
    const node = list.current
    if (!node || compact) return
    if (current === "new") node.scrollTop = 0
    else node.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "nearest" })
  }, [current, compact])
  return (
    <section className="recent-group" aria-label="最近会话">
      <div className="group-heading">
        <h2>最近会话</h2>
        {truncate ? (
          <button
            type="button"
            aria-label={expanded ? "收起最近会话" : "展开全部会话"}
            aria-expanded={expanded}
            onClick={() => expand(!expanded)}
          >
            {expanded ? "收起" : `全部 ${entries.length}`}
            <Icon name="down" size={14} />
          </button>
        ) : (
          entries.length > 0 && <span>{entries.length}</span>
        )}
      </div>
      <div className="recents" ref={list}>
        {!entries.length && <p className="no-history">发送第一条消息后，会话会显示在这里。</p>}
        {(truncate && !expanded ? entries.slice(0, limit) : entries).map((row) => (
          <EntryRow key={address(row)} row={row} {...navigation} />
        ))}
      </div>
    </section>
  )
}

type Controls = { start: () => void; search: () => void }

export function Sidebar({
  workspace,
  agents,
  failed,
  search,
  start,
  ...navigation
}: Navigation & Controls & { workspace?: Workspace; agents: Agent[]; failed: boolean }) {
  const [collapsed, collapse] = useState(false)
  return (
    <nav className="sidebar" aria-label="会话导航" data-collapsed={collapsed}>
      <div className="brand-row">
        {!collapsed && <Logo />}
        <Tool
          name="sidebar"
          label={collapsed ? "展开会话列表" : "收起会话列表"}
          aria-expanded={!collapsed}
          onClick={() => collapse(!collapsed)}
        />
      </div>
      <div className="rail-actions">
        <button type="button" aria-label="新讨论" title="新讨论" onClick={start}>
          <Icon name="write" size={17} />
          {!collapsed && "新讨论"}
        </button>
        <button
          type="button"
          aria-label="搜索会话"
          title="搜索会话 (⌘ K)"
          disabled={!workspace}
          onClick={search}
        >
          <Icon name="search" size={17} />
          {!collapsed && (
            <>
              搜索会话<kbd>⌘ K</kbd>
            </>
          )}
        </button>
      </div>
      {!collapsed &&
        (workspace ? (
          <Recents workspace={workspace} compact={false} {...navigation} />
        ) : failed ? (
          <p className="no-history">会话列表加载失败</p>
        ) : (
          <div className="history-loading" role="status" aria-label="正在加载会话列表">
            <span className="spinner" />
          </div>
        ))}
      <Harnesses agents={agents} collapsed={collapsed} />
    </nav>
  )
}

export function History({ workspace, current, select, close }: ListProps & { close: () => void }) {
  const [needle, filter] = useState("")
  const [cursor, choose] = useState(0)
  const list = useRef<HTMLDivElement>(null)
  const results = recentEntries(workspace).filter((row) => {
    const agents = "members" in row ? [...row.members, "codex", "讨论"] : [row.agent]
    return [row.title, row.id, "members" in row ? "多人讨论" : "单人会话", ...agents, ...agents.map(nameOf)]
      .join(" ")
      .toLowerCase()
      .includes(needle.trim().toLowerCase())
  })
  return (
    <Modal title="搜索会话" kind="history" close={close}>
      <label className="search">
        <Icon name="search" />
        <input
          data-focus=""
          type="search"
          aria-label="搜索会话"
          placeholder="搜索标题、助手或会话 ID"
          value={needle}
          onChange={(e) => {
            filter(e.target.value)
            choose(0)
          }}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || !results.length) return
            const entry = results[cursor]
            if (e.key === "Enter" && entry) {
              e.preventDefault()
              select(address(entry))
            }
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault()
              const index = (cursor + (e.key === "ArrowDown" ? 1 : -1) + results.length) % results.length
              choose(index)
              list.current?.querySelectorAll("button")[index]?.scrollIntoView({ block: "nearest" })
            }
          }}
        />
        {needle && (
          <Tool
            name="close"
            label="清空搜索"
            size={16}
            onClick={(e) => {
              filter("")
              choose(0)
              e.currentTarget.parentElement?.querySelector("input")?.focus()
            }}
          />
        )}
      </label>
      <div className="history-list" ref={list}>
        {results.map((row, i) => (
          <EntryRow
            key={address(row)}
            row={row}
            chosen={i === cursor}
            point={() => choose(i)}
            current={current}
            select={select}
          />
        ))}
        {!results.length && <p role="status">{needle ? "没找到匹配的会话" : "还没有会话记录"}</p>}
      </div>
    </Modal>
  )
}
