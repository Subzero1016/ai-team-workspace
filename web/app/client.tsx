"use client";
import { createContext, useContext, useState, type FormEvent, type ReactNode } from "react";
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from "@tanstack/react-query";

export type Row = {
  id: string; name?: string; role?: string; agent?: string; project?: string; parent?: string;
  title?: string; text?: string; created?: string; status?: string; enabled?: boolean;
  [key: string]: unknown;
};

export function workspaceHeaders() { return { "X-Workspace": sessionStorage.getItem("desk.company") || "local" }; }

export async function request<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const upload = body instanceof FormData;
  const res = await fetch("/api" + path, {
    method, headers: { ...workspaceHeaders(), ...(!upload && body !== undefined ? { "Content-Type": "application/json" } : {}) },
    body: upload ? body : body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const result = await res.json().catch(() => ({}));
    throw new Error(typeof result.detail === "string" ? result.detail : Array.isArray(result.detail)
      ? result.detail.map((item: { loc: string[]; msg: string }) => `${item.loc.slice(1).join(".")} · ${item.msg}`).join("；")
      : `请求失败（${res.status}）`);
  }
  return res.json();
}

const Client = createContext({ report: (_value: string) => {} });

export function Provider({ report, children }: { report: (msg: string) => void; children: ReactNode }) {
  const [client] = useState(() => new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } }));
  return <QueryClientProvider client={client}><Client.Provider value={{ report }}>{children}</Client.Provider></QueryClientProvider>;
}

export function useResource<T>(path: string, interval?: number | false, enabled = true) {
  return useQuery({ queryKey: [path], queryFn: () => request<T>(path), enabled, refetchInterval: interval });
}

export function useRows(path: string, enabled = true, interval?: number) {
  const result = useResource<Row[]>(path, interval, enabled);
  return { rows: result.data || [], error: result.error?.message, loading: result.isLoading };
}

export function useCall() {
  const { report } = useContext(Client);
  const client = useQueryClient();
  const [busy, setBusy] = useState(false);
  async function call<T = Row>(path: string, method: string, body?: unknown) {
    setBusy(true);
    try {
      const result = await request<T>(path, method, body);
      if (method !== "GET") await client.invalidateQueries();
      return result;
    } catch (err) {
      report(err instanceof Error ? err.message : "请求失败");
      return undefined;
    } finally {
      setBusy(false);
    }
  }
  return { call, busy, report };
}

export function fields(event: FormEvent<HTMLFormElement>) {
  event.preventDefault();
  return new FormData(event.currentTarget);
}

export const string = (data: FormData, key: string) => String(data.get(key) || "");
export const list = (data: FormData, key: string) => data.getAll(key).map(String);
export const selected = (data: FormData, key: string) => data.get(key) === "on";
export const number = (data: FormData, key: string, fallback = 0) => Number(data.get(key) || fallback);

export const statusText: Record<string, string> = {
  queued: "排队中", waiting: "等待依赖", running: "执行中", approval: "等待审批", verification:"等待人工核验",
  paused: "已暂停", success: "已完成", failed: "失败", cancelled: "已取消", skipped: "已跳过",
  pending: "待审批", approved: "已通过", rejected: "已拒绝", revoked: "已撤回", unread: "未读", processed: "已处理",
};

export function Status({ status }: { status?: string }) {
  return status ? <span className={`status ${status}`}>{statusText[status] || status}</span> : null;
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return <label className="field"><span>{label}</span>{children}</label>;
}

export function Choices({ name, rows, value, empty, labelKey = "name", multiple = false, required = false }: {
  name: string; rows: Row[]; value?: string | string[]; empty?: string; labelKey?: string; multiple?: boolean; required?: boolean;
}) {
  return <select name={name} defaultValue={value} multiple={multiple} required={required}>
    {!multiple && empty !== undefined && <option value="">{empty}</option>}
    {rows.map(row => <option key={row.id} value={row.id}>{String(row[labelKey] || row.id.slice(0, 8))}</option>)}
  </select>;
}

export function planVersion(value: unknown, state?: unknown) {
  if(typeof value==="number" && Number.isSafeInteger(value) && value>0) return "版本 "+value;
  return state==="pending"?"版本待定":"版本未记录";
}
export function validMetric(value: unknown): value is number {
  return typeof value==="number" && Number.isFinite(value) && value>=0;
}
export function decimal(value: unknown, digits:number) { return validMetric(value)?value.toFixed(digits):"未知"; }
export function metric(value: unknown) {
  return validMetric(value) ? String(value) : "未知";
}
export function date(value?: string) {
  return value && Number.isFinite(Date.parse(value)) ? new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(new Date(value)) : "时间未知";
}

export function Title({ title, detail, children }: { title: string; detail?: string; children?: ReactNode }) {
  return <div className="section-title"><div><h1>{title}</h1>{detail && <p>{detail}</p>}</div>{children}</div>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Limits({ value }: { value?: unknown }) {
  const existing = (value || {}) as Record<string, number>;
  return <details className="limits"><summary>运行限额</summary><div className="form-grid">
    {[
      ["concurrency", "并发数", 4, 1, 64], ["max_calls", "调用次数", 16, 1, 100],
      ["max_tokens", "Token 预算", 20000, 256, 250000], ["max_cost", "费用预算", 10, 0.01, 10000],
      ["timeout", "超时（秒）", 600, 30, 7200],
      ["total_calls", "累计调用上限（0 表示不限）", 0, 0, 1000000000],
      ["total_cost", "累计费用上限（0 表示不限）", 0, 0, 1000000000],
    ].map(([key, title, fallback, min, max]) => <Field key={key} label={String(title)}>
      <input name={String(key)} type="number" step={key === "max_cost" || key === "total_cost" ? "any" : "1"} min={min} max={max} defaultValue={existing[String(key)] ?? fallback} />
    </Field>)}
  </div></details>;
}

export function limits(data: FormData) {
  return { total_calls: number(data, "total_calls"), total_cost: number(data, "total_cost"), concurrency: number(data, "concurrency", 4), max_calls: number(data, "max_calls", 16),
    max_tokens: number(data, "max_tokens", 20000), max_cost: number(data, "max_cost", 10), timeout: number(data, "timeout", 600) };
}
