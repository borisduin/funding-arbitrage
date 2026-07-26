import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { WsClient } from "./ws";

/** A programmable WebSocket stand-in that we can drive from the test. */
class FakeSocket {
  static OPEN = 1;
  static CLOSED = 3;
  readyState = 0; // CONNECTING
  url: string;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onclose: ((ev: Event) => void) | null = null;
  sent: string[] = [];
  closed = false;
  constructor(url: string) { this.url = url; }
  send(data: string) { this.sent.push(data); }
  close() { this.closed = true; this.readyState = FakeSocket.CLOSED; this.onclose?.(new Event("close")); }
  // Test helpers
  simulateOpen() { this.readyState = FakeSocket.OPEN; this.onopen?.(new Event("open")); }
  simulateMessage(data: string) { this.onmessage?.(new MessageEvent("message", { data })); }
  simulateError() { this.onerror?.(new Event("error")); this.readyState = FakeSocket.CLOSED; this.onclose?.(new Event("close")); }
  simulateClose() { this.readyState = FakeSocket.CLOSED; this.onclose?.(new Event("close")); }
}

describe("WsClient", () => {
  let sockets: FakeSocket[];
  let socketFactory: (url: string) => WebSocket;

  beforeEach(() => {
    sockets = [];
    socketFactory = (url: string) => {
      const s = new FakeSocket(url);
      sockets.push(s);
      return s as unknown as WebSocket;
    };
  });
  afterEach(() => { vi.useRealTimers(); });

  it("opens a socket and emits 'open' when the server accepts", () => {
    const client = new WsClient({ url: "ws://test/ws", socketFactory });
    const opened = vi.fn();
    client.on("open", opened);
    client.connect();
    expect(sockets).toHaveLength(1);
    sockets[0].simulateOpen();
    expect(opened).toHaveBeenCalledOnce();
  });

  it("emits 'data' with parsed JSON when a text message arrives", () => {
    const client = new WsClient({ url: "ws://test/ws", socketFactory });
    const data = vi.fn();
    client.on("data", data);
    client.connect();
    sockets[0].simulateOpen();
    sockets[0].simulateMessage(JSON.stringify({ asset: "BTC", net_apr_pct: 12 }));
    expect(data).toHaveBeenCalledWith({ asset: "BTC", net_apr_pct: 12 });
  });

  it("emits 'data' with raw string if body is not valid JSON", () => {
    const client = new WsClient({ url: "ws://test/ws", socketFactory });
    const data = vi.fn();
    client.on("data", data);
    client.connect();
    sockets[0].simulateOpen();
    sockets[0].simulateMessage("not-json");
    expect(data).toHaveBeenCalledWith("not-json");
  });

  it("reconnects with exponential backoff after onclose", () => {
    vi.useFakeTimers();
    const client = new WsClient({ url: "ws://test/ws", socketFactory, baseBackoffMs: 100, maxBackoffMs: 800 });
    const retried = vi.fn();
    client.on("retry", retried);
    client.connect();
    sockets[0].simulateOpen();
    sockets[0].simulateClose();
    expect(sockets).toHaveLength(1);
    vi.advanceTimersByTime(100);
    expect(sockets).toHaveLength(2);
    sockets[1].simulateClose();
    vi.advanceTimersByTime(200);
    expect(sockets).toHaveLength(3);
    sockets[2].simulateClose();
    vi.advanceTimersByTime(400);
    expect(sockets).toHaveLength(4);
    expect(retried.mock.calls.map((c) => c[0])).toEqual([
      { attempt: 1, delayMs: 100 },
      { attempt: 2, delayMs: 200 },
      { attempt: 3, delayMs: 400 },
    ]);
  });

  it("stops reconnecting after disconnect()", () => {
    vi.useFakeTimers();
    const client = new WsClient({ url: "ws://test/ws", socketFactory, baseBackoffMs: 100 });
    client.connect();
    sockets[0].simulateOpen();
    client.disconnect();
    expect(sockets[0].closed).toBe(true);
    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(1); // no new sockets after disconnect
  });

  it("send() throws when socket is not open", () => {
    const client = new WsClient({ url: "ws://test/ws", socketFactory });
    client.connect();
    expect(() => client.send({ x: 1 })).toThrow(/not open/i);
  });

  it("send() forwards string and JSON payloads", () => {
    const client = new WsClient({ url: "ws://test/ws", socketFactory });
    client.connect();
    sockets[0].simulateOpen();
    client.send("hi");
    client.send({ ping: 1 });
    expect(sockets[0].sent).toEqual(["hi", JSON.stringify({ ping: 1 })]);
  });
});
