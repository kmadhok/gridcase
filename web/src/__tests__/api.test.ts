import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";

const FRIENDLY = "That question took too long to answer. Please try again in a minute.";
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("JSON requests", () => {
  it.each([200, 502, 504])("handles an HTML response with status %s", async (status) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<!DOCTYPE html>upstream", { status })));
    await expect(api.ask({ page: "now" }, "Volume?")).rejects.toThrow(FRIENDLY);
  });

  it("keeps a useful JSON rate-limit message", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "Too many questions; please wait a few minutes." }), { status: 429 })));
    await expect(api.ask({ page: "now" }, "Volume?")).rejects.toThrow("Too many questions");
  });

  it("aborts a question before the public proxy times out", async () => {
    vi.useFakeTimers();
    const fetch = vi.fn((_url: string, options: RequestInit) => new Promise((_resolve, reject) => {
      options.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    }));
    vi.stubGlobal("fetch", fetch);
    const result = expect(api.ask({ page: "now" }, "Volume?")).rejects.toThrow(FRIENDLY);
    await vi.advanceTimersByTimeAsync(90_000);
    await result;
    expect(fetch.mock.calls[0][1].signal?.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("covers a timeout while reading the response body", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn(async (_url: string, options: RequestInit) => ({
      ok: true, status: 200, json: () => new Promise((_resolve, reject) => {
        options.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      }),
    })));
    const result = expect(api.ask({ page: "now" }, "Volume?")).rejects.toThrow(FRIENDLY);
    await vi.advanceTimersByTimeAsync(90_000);
    await result;
  });

  it.each([() => api.now(), () => api.exploreInvestigate({ kpi: "volume_usd", filters: [], hour: "now" })])("uses friendly errors for the other JSON calls", async (request) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<!DOCTYPE html>", { status: 502 })));
    await expect(request()).rejects.toThrow("Please try again in a minute.");
  });

  it("uses the generic answer error for network failures", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    await expect(api.ask({ page: "now" }, "Volume?")).rejects.toThrow("Couldn't answer that just now. Please try again.");
  });

  it.each([400, 401, 403, 404, 422, 500])("does not describe status %s as a timeout", async (status) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "internal error detail" }), { status })));
    await expect(api.ask({ page: "now" }, "Volume?")).rejects.toThrow("Couldn't answer that just now. Please try again.");
  });

  it.each([502, 503, 504])("describes gateway status %s as slow", async (status) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "upstream" }), { status })));
    await expect(api.ask({ page: "now" }, "Volume?")).rejects.toThrow(FRIENDLY);
  });

  it("carries the HTTP status independently of the server text", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "Too many chart requests; please wait a few minutes." }), { status: 429 })));
    await expect(api.exploreSeries("volume_usd", "all", 72)).rejects.toMatchObject({ status: 429 });
  });

  it.each([
    () => api.now(), () => api.catalog(), () => api.case("c1"), () => api.digest(),
    () => api.exploreSeries("volume_usd", "all", 72),
  ])("does not add a deadline to data loads", async (request) => {
    vi.useFakeTimers();
    let finish!: (response: Response) => void;
    const fetch = vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; }));
    vi.stubGlobal("fetch", fetch);
    const result = request();
    expect(vi.getTimerCount()).toBe(0);
    expect(fetch.mock.calls[0]).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(100_000);
    finish(new Response("{}"));
    await result;
  });

  it("gives Explore questions the same deadline and slow-response message", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn((_url: string, options: RequestInit) => new Promise((_resolve, reject) => {
      options.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    })));
    const result = expect(api.exploreAsk({ question: "Volume?", page: { kpi: "volume_usd", filters: [], window: "last_3d", floor: null, ceiling: null, flagged_hours: [] }, history: [] })).rejects.toThrow(FRIENDLY);
    await vi.advanceTimersByTimeAsync(90_000);
    await result;
    expect(vi.getTimerCount()).toBe(0);
  });
});
