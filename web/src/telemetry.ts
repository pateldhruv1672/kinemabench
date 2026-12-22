/** Keeps the newest samples in flat arrays that can be drawn without copying. */
export class TelemetryBuffer {
  readonly t: Float64Array;
  readonly values: Float32Array[];
  length = 0;

  constructor(
    readonly channels: number,
    readonly keep: number,
  ) {
    // Twice the space, so old data is moved once per `keep` samples.
    this.t = new Float64Array(keep * 2);
    this.values = Array.from({ length: channels }, () => new Float32Array(keep * 2));
  }

  /** u32 samples | u32 channels | f64 t0 | f32 dt[n] | f32 values[channels][n] */
  push(data: ArrayBuffer): void {
    const view = new DataView(data);
    const n = view.getUint32(0, true);
    const channels = view.getUint32(4, true);
    if (channels !== this.channels || data.byteLength !== 16 + 4 * n * (channels + 1)) {
      throw new Error("Unexpected telemetry layout");
    }
    const skip = Math.max(0, n - this.keep);
    const count = n - skip;
    if (this.length + count > this.t.length) {
      const from = this.length - Math.min(this.length, this.keep - count);
      this.t.copyWithin(0, from, this.length);
      for (const v of this.values) v.copyWithin(0, from, this.length);
      this.length -= from;
    }
    const t0 = view.getFloat64(8, true);
    const dt = new Float32Array(data, 16, n);
    for (let i = 0; i < count; i++) this.t[this.length + i] = t0 + (dt[skip + i] as number);
    this.values.forEach((v, c) => {
      v.set(new Float32Array(data, 16 + 4 * n * (c + 1) + 4 * skip, count), this.length);
    });
    this.length += count;
  }

  get latest(): number {
    return this.length > 0 ? (this.t[this.length - 1] as number) : 0;
  }

  /** Index of the first sample at or after `time`. */
  indexOf(time: number): number {
    let low = 0;
    let high = this.length;
    while (low < high) {
      const mid = (low + high) >> 1;
      if ((this.t[mid] as number) < time) low = mid + 1;
      else high = mid;
    }
    return low;
  }
}
