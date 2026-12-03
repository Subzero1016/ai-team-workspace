import { afterEach, expect, test, vi } from "vitest";
import { readStream } from "./tasks";

afterEach(() => vi.unstubAllGlobals());

test("立即离开详情时不发起订阅", async () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  const controller = new AbortController();
  const done = readStream("run-1", controller.signal, vi.fn());
  controller.abort();
  await done;
  expect(fetch).not.toHaveBeenCalled();
});

test("等待响应时取消连接", async () => {
  vi.stubGlobal("sessionStorage", { getItem: () => null });
  const fetch = vi.fn((_url: string, { signal }: RequestInit) => new Promise<Response>((_, reject) => {
    signal!.addEventListener("abort", () => reject(signal!.reason), { once: true });
  }));
  vi.stubGlobal("fetch", fetch);
  const controller = new AbortController();
  const done = readStream("run-1", controller.signal, vi.fn());
  await vi.waitFor(() => expect(fetch).toHaveBeenCalledOnce());
  controller.abort();
  await done;
  expect(fetch.mock.calls[0][1].signal?.aborted).toBe(true);
});

test("已收到事件时关闭读取器，保留工作区与断点，避免重复交付", async () => {
  vi.stubGlobal("sessionStorage", { getItem: () => "team-1" });
  const cancel = vi.fn();
  const body = new ReadableStream({
    start(stream) {
      stream.enqueue(new TextEncoder().encode('data: {"id":1}\n\ndata: {"id":2}\n\n'));
    },
    cancel,
  });
  const fetch = vi.fn((_url: string, _options: RequestInit) => Promise.resolve(new Response(body)));
  vi.stubGlobal("fetch", fetch);
  const controller = new AbortController();
  const read = vi.fn();
  const done = readStream("run-1", controller.signal, read, { cursor: 1, includeDeltas: false });
  await vi.waitFor(() => expect(read).toHaveBeenCalledWith({ id: 2 }));
  controller.abort();
  await done;
  expect(read).toHaveBeenCalledOnce();
  expect(cancel).toHaveBeenCalledOnce();
  expect(body.locked).toBe(false);
  const [url, options] = fetch.mock.calls[0];
  expect(url).toBe("/api/runs/run-1/stream?after=1&include_deltas=false");
  expect(options.headers).toEqual({ "X-Workspace": "team-1" });
  expect(options.signal?.aborted).toBe(false);
});
