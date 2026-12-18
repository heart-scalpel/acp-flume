import { QueryClient, useQuery } from "@tanstack/react-query"
import { useEffect, useState } from "react"
import type { Ask, HostCommand, Note, OpenTopic, Return } from "./contract"
import {
  isExchange,
  isFailure,
  isId,
  isOpenTopic,
  isSession,
  isThreads,
  isTopic,
  isWorkspace,
} from "./validate.cjs"

export const queries = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, retryDelay: 700, refetchOnWindowFocus: true },
  },
})

async function request<T>(
  path: string,
  validate: (value: unknown) => value is T,
  payload?: Ask | Return | OpenTopic | Note | HostCommand | null,
  signal?: AbortSignal,
): Promise<T> {
  const timeout = AbortSignal.timeout(25000)
  let response: Response
  try {
    response = await fetch(`/api/${path}`, {
      headers: { "X-Flume-Client": "1", "Content-Type": "application/json" },
      method: payload === undefined ? "GET" : "POST",
      body: payload ? JSON.stringify(payload) : undefined,
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    })
  } catch (error) {
    if (signal?.aborted) throw error
    throw new Error(
      timeout.aborted ? "请求超时，请核对会话后重试。" : "无法连接本机服务，请检查 Flume 是否正在运行。",
    )
  }
  const value: unknown = await response.json()
  if (response.ok && validate(value)) return value
  if (isFailure(value)) throw new Error(value.message)
  throw new Error("服务响应格式异常，请刷新页面。")
}

export const api = {
  discuss: async (start: Omit<OpenTopic, "members"> & { members: string[] }) => {
    if (!isOpenTopic(start)) throw new Error("请检查讨论成员、问题和上下文长度。")
    return request("topics", isTopic, start)
  },
  post: (id: string, note: Note) => request(`topics/${id}/posts`, isTopic, note),
  host: (id: string, command: HostCommand) => request(`topics/${id}/host`, isTopic, command),
  retryTopic: (id: string) => request(`topics/${id}/retry`, isTopic, null),
  ask: (ask: Ask) => request("turns", isExchange, ask),
  cancel: (id: string) => request(`turns/${id}/cancel`, isExchange, null),
  deliver: (id: string, transfer: Return) => request(`turns/${id}/deliver`, isExchange, transfer),
  threads: (query: string, cursor: string | null, signal: AbortSignal) => {
    const params = new URLSearchParams({ q: query })
    if (cursor) params.set("cursor", cursor)
    return request(`threads?${params}`, isThreads, undefined, signal)
  },
}

export function refresh() {
  void queries.invalidateQueries({ queryKey: ["desk"] })
}

export function useWorkspace() {
  return useQuery({
    queryKey: ["desk", "workspace"],
    queryFn: () => request("workspace", isWorkspace),
  })
}

export function useSession(id: string) {
  return useQuery({
    queryKey: ["desk", "session", id],
    enabled: Boolean(id),
    queryFn: () => request(`sessions/${encodeURIComponent(id)}`, isSession),
  })
}

export function useTopic(id: string) {
  return useQuery({
    queryKey: ["desk", "topic", id],
    enabled: Boolean(id),
    queryFn: () => request(`topics/${encodeURIComponent(id)}`, isTopic),
    refetchInterval: 5000,
  })
}

export function usePreview(id: string) {
  return useQuery({
    queryKey: ["preview", id],
    queryFn: () => request(`turns/${id}`, isExchange),
    gcTime: 0,
  })
}

export function useConnection() {
  const [online, setOnline] = useState<boolean | null>(null)
  useEffect(() => {
    const stream = new EventSource("/api/events")
    stream.onopen = () => setOnline(true)
    stream.onerror = () => setOnline(false)
    stream.onmessage = refresh
    stream.addEventListener("bridge", ({ data }) => {
      if (data === "online" || data === "offline") setOnline(data === "online")
    })
    stream.addEventListener("preview", ({ data }) => {
      if (!isId(data)) return
      void queries.invalidateQueries({ queryKey: ["preview", data] })
      void queries.invalidateQueries({ queryKey: ["desk", "topic"] }, { cancelRefetch: false })
    })
    return () => stream.close()
  }, [])
  return online
}
