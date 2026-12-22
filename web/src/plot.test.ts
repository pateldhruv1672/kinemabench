import { describe, expect, it } from "vitest";
import { ticks } from "./plot";
import { TelemetryBuffer } from "./telemetry";

function packet(t0: number, n: number, channels: number, first: number): ArrayBuffer {
  const data = new ArrayBuffer(16 + 4 * n * (channels + 1));
  const view = new DataView(data);
  view.setUint32(0, n, true);
  view.setUint32(4, channels, true);
  view.setFloat64(8, t0, true);
  for (let i = 0; i < n; i++) {
    view.setFloat32(16 + 4 * i, i / 1000, true);
    for (let c = 0; c < channels; c++) {
      view.setFloat32(16 + 4 * (n * (c + 1) + i), first + i + c * 1e5, true);
    }
  }
  return data;
}

describe("TelemetryBuffer", () => {
  it("keeps the newest samples in order through many wraps", () => {
    const buffer = new TelemetryBuffer(2, 100);
    for (let k = 0; k < 200; k++) buffer.push(packet(k * 0.017, 17, 2, k * 17));
    expect(buffer.length).toBeGreaterThanOrEqual(100);
    const last = buffer.length - 1;
    for (let i = 0; i < 100; i++) {
      expect(buffer.values[0]?.[last - i]).toBe(3399 - i);
      expect(buffer.values[1]?.[last - i]).toBe(3399 - i + 1e5);
      expect(buffer.t[last - i]).toBeCloseTo((3399 - i) / 1000, 5);
    }
    expect(buffer.indexOf(3.3)).toBe(last - 99);
  });
  it("copes with a packet larger than the buffer", () => {
    const buffer = new TelemetryBuffer(1, 10);
    buffer.push(packet(0, 50, 1, 0));
    expect([buffer.length, buffer.values[0]?.[9]]).toEqual([10, 49]);
  });
  it("rejects an unexpected layout", () => {
    expect(() => new TelemetryBuffer(3, 10).push(packet(0, 5, 2, 0))).toThrow("layout");
  });
});

describe("ticks", () => {
  it("lands on round numbers", () => {
    expect(ticks(-1, 11, 5)).toEqual([0, 5, 10]);
    expect(ticks(0, 0, 5)).toEqual([]);
  });
});
