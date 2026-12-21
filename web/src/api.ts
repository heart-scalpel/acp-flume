import { QueryClient, useMutation, useQuery } from "@tanstack/react-query"
import { useEffect, useState } from "react"
import type {
  Ask,
  HistoryRef,
  HostCommand,
  Note,
  OpenTopic,
  Return,
  SetArchive,
  SetLevel,
  Workspace,
} from "./contract"
import {
  isAgent,
  isAsk,
  isExchange,
  isFailure,
  isHarnessCatalog,
  isHostCommand,
  isId,
  isNote,
  isOpenTopic,
  isReturn,
  isSession,
  isSetArchive,
  isSetLevel,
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
  payload?: Ask | Return | OpenTopic | Note | HostCommand | SetLevel | SetArchive | null,
  signal?: AbortSignal,
  timeoutMs = 25000,
): Promise<T> {
  const timeout = AbortSignal.timeout(timeoutMs)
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
  const value: unknown = await response.json().catch((error: unknown) => {
    throw new Error("服务响应无法读取，请检查本机服务。", { cause: error })
  })
  if (response.ok && validate(value)) return value
  if (isFailure(value)) throw new Error(value.message)
  throw new Error("服务响应格式异常，请刷新页面。")
}

export const api = {
  discuss: async (start: Omit<OpenTopic, "members"> & { members: string[] }) => {
    if (!isOpenTopic(start)) throw new Error("请检查讨论成员、问题和上下文长度。")
    return request("topics", isTopic, start)
  },
  post: async (id: string, note: Note) => {
    if (!isId(id) || !isNote(note)) throw new Error("请检查接收人、问题长度及当前轮次。")
    return request(`topics/${id}/posts`, isTopic, note)
  },
  host: async (id: string, command: HostCommand) => {
    if (!isId(id) || !isHostCommand(command)) throw new Error("主持操作或轮次无效，请刷新讨论。")
    return request(`topics/${id}/host`, isTopic, command)
  },
  retryTopic: (id: string) => request(`topics/${id}/retry`, isTopic, null),
  ask: async (ask: Ask) => {
    if (!isAsk(ask)) throw new Error("请检查助手、问题长度和回传位置。")
    return request("turns", isExchange, ask)
  },
  cancel: (id: string) => request(`turns/${id}/cancel`, isExchange, null),
  deliver: async (id: string, transfer: Return) => {
    if (!isId(id) || !isReturn(transfer)) throw new Error("回传位置无效。")
    return request(`turns/${id}/deliver`, isExchange, transfer)
  },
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

export function useArchive(enabled: boolean) {
  return useQuery({
    queryKey: ["desk", "archive"],
    queryFn: () => request("archive", isWorkspace),
    enabled,
    gcTime: 0,
  })
}

export function useSetArchive() {
  return useMutation({
    mutationFn: async (data: { items: HistoryRef[]; archived: boolean }) => {
      if (!isSetArchive(data)) throw new Error("请选择要操作的会话。")
      return request("archive", isWorkspace, data)
    },
    onSuccess: (workspace) => queries.setQueryData(["desk", "workspace"], workspace),
    onSettled: refresh,
  })
}

const catalogKey = (name: string) => ["harnesses", name]

export function useCatalog(name: string) {
  return useQuery({
    queryKey: catalogKey(name),
    queryFn: ({ client, queryKey }) => {
      const refresh = client.getQueryData(queryKey) ? "?refresh=true" : ""
      return request(
        `harnesses/${encodeURIComponent(name)}${refresh}`,
        isHarnessCatalog,
        undefined,
        undefined,
        55000,
      )
    },
    staleTime: 240000,
    retry: false,
  })
}

export function useSetLevel(name: string) {
  return useMutation({
    mutationFn: async (payload: SetLevel) => {
      if (!isSetLevel(payload)) throw new Error("请重新选择强度。")
      return request(`harnesses/${encodeURIComponent(name)}`, isAgent, payload)
    },
    onSuccess: (agent) => {
      queries.setQueryData<Workspace>(["desk", "workspace"], (ws) =>
        ws ? { ...ws, agents: ws.agents.map((item) => (item.name === name ? agent : item)) } : ws,
      )
    },
    onError: () => void queries.invalidateQueries({ queryKey: catalogKey(name) }),
    onSettled: refresh,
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
    let disconnected = false
    const reconnect = () => {
      void queries.invalidateQueries({ queryKey: ["harnesses"] })
      refresh()
      disconnected = false
    }
    stream.onopen = () => {
      setOnline(true)
      if (disconnected) reconnect()
    }
    stream.onerror = () => {
      disconnected = true
      setOnline(false)
    }
    stream.onmessage = refresh
    stream.addEventListener("bridge", ({ data }) => {
      if (data === "online" || data === "offline") {
        setOnline(data === "online")
        if (data === "offline") disconnected = true
        else if (disconnected) reconnect()
      }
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
