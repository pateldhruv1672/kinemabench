/** A time-series plot: WebGL for the traces, a 2D canvas behind it for the axes. */

export interface Trace {
  color: string;
  t: ArrayLike<number>;
  y: ArrayLike<number>;
  start: number;
  end: number;
}

export interface Mark {
  from: number;
  to: number;
  color: string;
}

export interface Frame {
  from: number;
  to: number;
  traces: Trace[];
  marks?: Mark[];
  cursor?: number | undefined;
  /** Smallest y span, so sensor noise does not fill the whole plot. */
  minSpan: number;
}

const VERTEX = `
attribute vec2 p; uniform vec4 view; uniform float shift;
void main() { gl_Position = vec4(p * view.xy + view.zw + vec2(0.0, shift), 0.0, 1.0); }`;
const FRAGMENT = `precision mediump float; uniform vec4 color; void main() { gl_FragColor = color; }`;
const LEFT = 56;
const BOTTOM = 20;
const TOP = 6;
/** A longer hole than this is drawn as a break, not as a line across it. */
const BREAK_S = 0.1;

/** Round tick positions covering a range, about `count` of them. */
export function ticks(low: number, high: number, count: number): number[] {
  const raw = (high - low) / Math.max(1, count);
  if (!(raw > 0) || !Number.isFinite(raw)) return [];
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = ([1, 2, 5, 10].find((m) => m * power >= raw) ?? 10) * power;
  const out: number[] = [];
  // Adding zero turns -0 into 0, which would print as "-0".
  for (let i = Math.ceil(low / step); i * step <= high; i++) out.push(i * step + 0);
  return out;
}

export function format(value: number): string {
  return Number(value.toPrecision(6)).toLocaleString("en", { maximumFractionDigits: 4 });
}

export class Plot {
  private readonly gl: WebGLRenderingContext | null;
  private readonly axes: CanvasRenderingContext2D;
  private uniforms: {
    view: WebGLUniformLocation | null;
    shift: WebGLUniformLocation | null;
    color: WebGLUniformLocation | null;
  } | null = null;
  private points = new Float32Array(0);
  private low = 0;
  private high = 0;
  private lost = false;

  constructor(
    private readonly traceCanvas: HTMLCanvasElement,
    private readonly axesCanvas: HTMLCanvasElement,
  ) {
    this.gl = traceCanvas.getContext("webgl", { antialias: true });
    this.axes = axesCanvas.getContext("2d") as CanvasRenderingContext2D;
    this.setUp();
    traceCanvas.addEventListener("webglcontextlost", this.onLost);
    traceCanvas.addEventListener("webglcontextrestored", this.onRestored);
  }

  dispose(): void {
    this.traceCanvas.removeEventListener("webglcontextlost", this.onLost);
    this.traceCanvas.removeEventListener("webglcontextrestored", this.onRestored);
  }

  private readonly onLost = (event: Event) => {
    event.preventDefault();
    this.lost = true;
  };
  private readonly onRestored = () => {
    this.lost = false;
    this.setUp();
  };

  private setUp(): void {
    const gl = this.gl;
    if (!gl || gl.isContextLost()) return;
    const program = gl.createProgram();
    for (const [type, source] of [
      [gl.VERTEX_SHADER, VERTEX],
      [gl.FRAGMENT_SHADER, FRAGMENT],
    ] as const) {
      const shader = gl.createShader(type) as WebGLShader;
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    // biome-ignore lint/correctness/useHookAtTopLevel: a WebGL call, not a React hook
    gl.useProgram(program);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    const p = gl.getAttribLocation(program, "p");
    gl.enableVertexAttribArray(p);
    gl.vertexAttribPointer(p, 2, gl.FLOAT, false, 0, 0);
    this.uniforms = {
      view: gl.getUniformLocation(program, "view"),
      shift: gl.getUniformLocation(program, "shift"),
      color: gl.getUniformLocation(program, "color"),
    };
  }

  /** Time under a horizontal position in CSS pixels. */
  timeAt(x: number, frame: { from: number; to: number }): number {
    const width = this.axesCanvas.clientWidth - LEFT;
    const ratio = Math.min(1, Math.max(0, (x - LEFT) / Math.max(1, width)));
    return frame.from + ratio * (frame.to - frame.from);
  }

  draw(frame: Frame): void {
    const scale = window.devicePixelRatio || 1;
    const width = this.axesCanvas.clientWidth;
    const height = this.axesCanvas.clientHeight;
    if (width === 0 || height === 0) return;
    for (const canvas of [this.traceCanvas, this.axesCanvas]) {
      const w = Math.round(canvas.clientWidth * scale);
      const h = Math.round(canvas.clientHeight * scale);
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
      }
    }
    this.fitRange(frame);
    this.drawAxes(frame, width, height, scale);
    if (this.gl && this.uniforms && !this.lost) this.drawGl(this.gl, frame, scale);
    else this.draw2d(frame, width, height);
  }

  /** Grows at once, shrinks only when mostly empty, so the scale holds still. */
  private fitRange(frame: Frame): void {
    let low = Number.POSITIVE_INFINITY;
    let high = Number.NEGATIVE_INFINITY;
    for (const { y, start, end } of frame.traces) {
      for (let i = start; i < end; i++) {
        const v = y[i] as number;
        if (v < low) low = v;
        if (v > high) high = v;
      }
    }
    if (low > high) [low, high] = [0, 0];
    const span = Math.max(high - low, frame.minSpan);
    const middle = (high + low) / 2;
    const [wantLow, wantHigh] = [middle - span * 0.58, middle + span * 0.58];
    const outside = low < this.low || high > this.high || this.low === this.high;
    if (outside || wantHigh - wantLow < 0.6 * (this.high - this.low)) {
      this.low = wantLow;
      this.high = wantHigh;
    }
  }

  private drawGl(gl: WebGLRenderingContext, frame: Frame, scale: number): void {
    const { width, height } = this.traceCanvas;
    gl.viewport(0, 0, width, height);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    // Times are sent relative to the window start: 32-bit floats would lose
    // millisecond resolution after a few hours otherwise.
    const sx = 2 / (frame.to - frame.from);
    const sy = 2 / (this.high - this.low);
    gl.uniform4f(this.uniforms?.view ?? null, sx, sy, -1, -1 - this.low * sy);
    for (const trace of frame.traces) {
      const n = trace.end - trace.start;
      if (n < 1) continue;
      if (this.points.length < n * 2) this.points = new Float32Array(n * 3);
      const breaks = [0];
      for (let i = 0; i < n; i++) {
        const t = trace.t[trace.start + i] as number;
        this.points[i * 2] = t - frame.from;
        this.points[i * 2 + 1] = trace.y[trace.start + i] as number;
        if (i > 0 && this.isBreak(t - (trace.t[trace.start + i - 1] as number), frame))
          breaks.push(i);
      }
      breaks.push(n);
      gl.bufferData(gl.ARRAY_BUFFER, this.points.subarray(0, n * 2), gl.STREAM_DRAW);
      const [r, g, b] = rgb(trace.color);
      gl.uniform4f(this.uniforms?.color ?? null, r, g, b, 1);
      // WebGL lines are one device pixel wide, so sharp screens need more passes.
      for (let pass = 0; pass < Math.ceil(scale * 1.25); pass++) {
        gl.uniform1f(this.uniforms?.shift ?? null, (pass * 2) / height);
        for (let k = 0; k + 1 < breaks.length; k++) {
          const from = breaks[k] as number;
          gl.drawArrays(gl.LINE_STRIP, from, (breaks[k + 1] as number) - from);
        }
      }
    }
  }

  private isBreak(step: number, frame: Frame): boolean {
    return step > Math.max(BREAK_S, (frame.to - frame.from) / 100);
  }

  private draw2d(frame: Frame, width: number, height: number): void {
    const c = this.axes;
    const [w, h] = [width - LEFT, height - BOTTOM - TOP];
    c.save();
    c.beginPath();
    c.rect(LEFT, TOP, w, h);
    c.clip();
    c.lineWidth = 1.25;
    for (const trace of frame.traces) {
      c.strokeStyle = trace.color;
      c.beginPath();
      for (let i = trace.start; i < trace.end; i++) {
        const t = trace.t[i] as number;
        const x = LEFT + ((t - frame.from) / (frame.to - frame.from)) * w;
        const y = TOP + (1 - ((trace.y[i] as number) - this.low) / (this.high - this.low)) * h;
        const fresh = i === trace.start || this.isBreak(t - (trace.t[i - 1] as number), frame);
        if (fresh) c.moveTo(x, y);
        else c.lineTo(x, y);
      }
      c.stroke();
    }
    c.restore();
  }

  private drawAxes(frame: Frame, width: number, height: number, scale: number): void {
    const c = this.axes;
    const style = getComputedStyle(this.axesCanvas);
    const [w, h] = [width - LEFT, height - BOTTOM - TOP];
    const x = (t: number) => LEFT + ((t - frame.from) / (frame.to - frame.from)) * w;
    c.setTransform(scale, 0, 0, scale, 0, 0);
    c.clearRect(0, 0, width, height);
    for (const mark of frame.marks ?? []) {
      const [a, b] = [Math.max(LEFT, x(mark.from)), Math.min(width, x(mark.to))];
      if (b < LEFT || a > width) continue;
      c.globalAlpha = 0.25;
      c.fillStyle = mark.color;
      c.fillRect(a, TOP, Math.max(3, b - a), h);
      c.globalAlpha = 1;
    }
    c.font = "12px system-ui, sans-serif";
    c.fillStyle = style.color;
    c.strokeStyle = style.borderColor;
    c.lineWidth = 1;
    c.textBaseline = "middle";
    c.textAlign = "right";
    for (const v of ticks(this.low, this.high, h / 40)) {
      const y = Math.round(TOP + (1 - (v - this.low) / (this.high - this.low)) * h) + 0.5;
      c.beginPath();
      c.moveTo(LEFT, y);
      c.lineTo(width, y);
      c.stroke();
      c.fillText(format(v), LEFT - 8, y);
    }
    c.textBaseline = "alphabetic";
    c.textAlign = "center";
    for (const t of ticks(frame.from, frame.to, w / 90)) {
      if (x(t) > LEFT + 14 && x(t) < width - 14) c.fillText(`${format(t)} s`, x(t), height - 4);
    }
    if (frame.cursor !== undefined && frame.cursor >= frame.from && frame.cursor <= frame.to) {
      c.strokeStyle = style.color;
      c.beginPath();
      c.moveTo(x(frame.cursor), TOP);
      c.lineTo(x(frame.cursor), TOP + h);
      c.stroke();
    }
  }
}

function rgb(hex: string): [number, number, number] {
  const n = Number.parseInt(hex.slice(1), 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}
