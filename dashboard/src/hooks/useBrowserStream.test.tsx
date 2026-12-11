import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useBrowserStream } from "./useBrowserStream";

class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readyState = FakeWebSocket.CONNECTING;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  readonly sent: string[] = [];

  constructor(readonly url: string) {
    FakeWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = FakeWebSocket.CLOSED;
  }

  emitOpen() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.(new Event("open"));
  }

  emitError() {
    this.onerror?.(new Event("error"));
  }
}

const callbacks = () => ({
  onFrame: vi.fn(),
  onStatusChange: vi.fn(),
  onError: vi.fn(),
});

beforeEach(() => {
  FakeWebSocket.instances = [];
  vi.stubGlobal("WebSocket", FakeWebSocket);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("useBrowserStream", () => {
  it("ignores errors from a socket detached by disconnect", () => {
    const { result } = renderHook(() => useBrowserStream());
    act(() => {
      result.current.connect("https://example.com", 800, 600, callbacks());
    });
    expect(result.current.status).toBe("connecting");
    const stale = FakeWebSocket.instances[0]!;

    act(() => {
      result.current.disconnect();
    });
    expect(result.current.status).toBe("idle");
    expect(stale.onerror).toBeNull();

    act(() => {
      stale.emitError();
    });
    expect(result.current.status).toBe("idle");
  });

  it("ignores events from a socket superseded by a newer connection", () => {
    const { result } = renderHook(() => useBrowserStream());
    act(() => {
      result.current.connect("https://example.com", 800, 600, callbacks());
    });
    const stale = FakeWebSocket.instances[0]!;

    act(() => {
      result.current.connect("https://example.org", 800, 600, callbacks());
    });
    const current = FakeWebSocket.instances[1]!;
    expect(stale.onerror).toBeNull();
    expect(stale.onclose).toBeNull();

    act(() => {
      stale.emitError();
    });
    expect(result.current.status).toBe("connecting");

    act(() => {
      current.emitOpen();
    });
    expect(JSON.parse(current.sent[0]!).url).toBe("https://example.org");
  });
});
