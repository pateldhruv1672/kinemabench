import { useEffect, useMemo, useRef, useState } from "react";
import { type BenchEvent, message, type RecordingSummary, request, type WindowData } from "./api";
import { GROUPS, type Group, Legend, label, palette } from "./live";
import { format, Plot } from "./plot";

interface Range {
  from: number;
  to: number;
}
const MIN_SPAN_S = 0.02;
const COLORS = { contact: "#2f9e6e", saturation: "#d93636", gap: "#8a8f98" };
const KIND = { contact: "Contact", saturation: "Saturation", gap: "Missing data" };

export function Replay() {
  const [files, setFiles] = useState<{ name: string; bytes: number }[] | null>(null);
  const [name, setName] = useState<string | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    request<{ name: string; bytes: number }[]>("/api/recordings").then(
      (list) => {
        setFiles(list);
        setName(list[0]?.name ?? null);
      },
      (e: unknown) => setError(message(e)),
    );
  }, []);

  return (
    <main className="replay">
      {error && <p className="bad">{error}</p>}
      {files?.length === 0 && (
        <p className="soft">No recordings yet. Make one from the Live tab.</p>
      )}
      {files && files.length > 0 && (
        <div className="buttons">
          <label>
            Recording{" "}
            <select value={name ?? ""} onChange={(e) => setName(e.target.value)}>
              {files.map((f) => (
                <option key={f.name}>{f.name}</option>
              ))}
            </select>
          </label>
          {name && (
            <a href={`/api/recordings/${encodeURIComponent(name)}/file`} download>
              Download
            </a>
          )}
        </div>
      )}
      {name && <Player key={name} name={name} />}
    </main>
  );
}

function Player({ name }: { name: string }) {
  const base = `/api/recordings/${encodeURIComponent(name)}`;
  const [info, setInfo] = useState<RecordingSummary | null>(null);
  const [range, setRange] = useState<Range>({ from: 0, to: 1 });
  const [cursor, setCursor] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [data, setData] = useState<WindowData | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    request<RecordingSummary>(base).then(
      (s) => {
        setInfo(s);
        setRange({ from: s.start_s, to: Math.max(s.end_s, s.start_s + MIN_SPAN_S) });
        setCursor(s.start_s);
      },
      (e: unknown) => setError(message(e)),
    );
  }, [base]);

  useEffect(() => {
    if (!info) return;
    let current = true;
    const timer = setTimeout(() => {
      request<WindowData>(`${base}/window?start=${range.from}&end=${range.to}&points=1200`).then(
        (d) => {
          if (!current) return;
          setData(d);
          setError("");
        },
        (e: unknown) => current && setError(message(e)),
      );
    }, 60);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [base, info, range]);

  useEffect(() => {
    if (!playing || !info) return;
    let request = 0;
    let last = performance.now();
    const step = (now: number) => {
      const dt = (now - last) / 1000;
      last = now;
      setCursor((c) => Math.min(info.end_s, c + dt));
      request = requestAnimationFrame(step);
    };
    request = requestAnimationFrame(step);
    return () => cancelAnimationFrame(request);
  }, [playing, info]);
  useEffect(() => {
    if (info && cursor >= info.end_s) setPlaying(false);
    // Turn the page when playback runs off the visible window.
    if (playing && cursor > range.to) {
      setRange({ from: range.to, to: range.to + (range.to - range.from) });
    }
  }, [cursor, info, playing, range]);

  if (!info) return error ? <p className="bad">{error}</p> : <p className="soft">Loading…</p>;

  const clamp = (from: number, to: number): Range => {
    const total = Math.max(MIN_SPAN_S, info.end_s - info.start_s);
    const span = Math.min(total, Math.max(MIN_SPAN_S, to - from));
    const start = Math.min(Math.max(info.start_s, from), info.start_s + total - span);
    return { from: start, to: start + span };
  };
  const zoom = (factor: number, around: number) =>
    setRange((r) => clamp(around - (around - r.from) * factor, around + (r.to - around) * factor));
  const jump = (e: BenchEvent) => {
    const pad = Math.max(0.1, (e.end_s - e.start_s) * 0.5);
    setRange(clamp(e.start_s - pad, e.end_s + pad));
    setCursor(e.start_s);
    setPlaying(false);
  };

  return (
    <>
      <div className="buttons">
        <button
          type="button"
          className="primary"
          onClick={() => {
            if (cursor >= info.end_s) {
              setCursor(info.start_s);
              setRange(clamp(info.start_s, info.start_s + range.to - range.from));
            }
            setPlaying(!playing);
          }}
        >
          {playing ? "Pause" : "Play"}
        </button>
        <button type="button" onClick={() => zoom(0.5, cursor)}>
          Zoom in
        </button>
        <button type="button" onClick={() => zoom(2, cursor)}>
          Zoom out
        </button>
        <button type="button" onClick={() => setRange(clamp(info.start_s, info.end_s))}>
          Whole run
        </button>
        <output className="time">{(cursor - info.start_s).toFixed(3)} s</output>
      </div>
      <Overview info={info} range={range} cursor={cursor} />
      <input
        className="scrubber"
        type="range"
        aria-label="Time"
        min={info.start_s}
        max={info.end_s}
        step="any"
        value={cursor}
        onChange={(e) => {
          const t = Number(e.target.value);
          setCursor(t);
          setPlaying(false);
          if (t < range.from || t > range.to) {
            const half = (range.to - range.from) / 2;
            setRange(clamp(t - half, t + half));
          }
        }}
      />
      {error && <p className="bad">{error}</p>}
      <div className="split">
        <div className="plots">
          {data &&
            GROUPS.map((g) => (
              <ReplayPlot
                key={g.title}
                group={g}
                info={info}
                data={data}
                range={range}
                cursor={cursor}
                onCursor={(t) => {
                  setCursor(t);
                  setPlaying(false);
                }}
                onZoom={zoom}
              />
            ))}
        </div>
        <aside>
          <h2>
            Events <span className="soft">{info.events.length}</span>
          </h2>
          {info.events.length === 0 && (
            <p className="soft">No contacts, saturation or missing data.</p>
          )}
          <ul className="events">
            {info.events.slice(0, 300).map((e) => (
              <li key={`${e.kind} ${e.channel} ${e.start_s}`}>
                <button type="button" onClick={() => jump(e)}>
                  <i style={{ background: COLORS[e.kind] }} />
                  <span>
                    <strong>{KIND[e.kind]}</strong> {e.channel && label(e.channel)}
                    <br />
                    <span className="soft">
                      {(e.start_s - info.start_s).toFixed(3)} s, {e.detail}
                    </span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
          {info.events.length > 300 && <p className="soft">Showing the first 300.</p>}
        </aside>
      </div>
    </>
  );
}

function Overview(props: { info: RecordingSummary; range: Range; cursor: number }) {
  const { info, range } = props;
  const span = Math.max(MIN_SPAN_S, info.end_s - info.start_s);
  const at = (t: number) => ((t - info.start_s) / span) * 100;
  return (
    <div className="overview" aria-hidden="true">
      <i
        className="visible"
        style={{ left: `${at(range.from)}%`, width: `${at(range.to) - at(range.from)}%` }}
      />
      {info.events.map((e) => (
        <i
          key={`${e.kind} ${e.channel} ${e.start_s}`}
          style={{
            left: `${at(e.start_s)}%`,
            width: `max(2px, ${at(e.end_s) - at(e.start_s)}%)`,
            background: COLORS[e.kind],
          }}
        />
      ))}
    </div>
  );
}

function ReplayPlot(props: {
  group: Group;
  info: RecordingSummary;
  data: WindowData;
  range: Range;
  cursor: number;
  onCursor: (t: number) => void;
  onZoom: (factor: number, around: number) => void;
}) {
  const { group, info, data, range, cursor } = props;
  const traces = useRef<HTMLCanvasElement>(null);
  const axes = useRef<HTMLCanvasElement>(null);
  const plot = useRef<Plot | null>(null);
  const zoomRef = useRef(props.onZoom);
  zoomRef.current = props.onZoom;
  const rangeRef = useRef(range);
  rangeRef.current = range;
  const names = useMemo(() => Object.keys(data.channels).filter(group.match), [data, group]);

  // Each bucket becomes a vertical min-to-max stroke.
  const lines = useMemo(() => {
    const t = new Float64Array(data.t.length * 2);
    data.t.forEach((v, i) => {
      t[i * 2] = v;
      t[i * 2 + 1] = v;
    });
    return names.map((n) => {
      const c = data.channels[n] as { min: number[]; max: number[] };
      const y = new Float32Array(t.length);
      c.min.forEach((v, i) => {
        y[i * 2] = v;
        y[i * 2 + 1] = c.max[i] as number;
      });
      return { t, y };
    });
  }, [data, names]);

  useEffect(() => {
    const canvas = axes.current as HTMLCanvasElement;
    const p = new Plot(traces.current as HTMLCanvasElement, canvas);
    plot.current = p;
    const wheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey && !e.altKey) return; // plain scrolling moves the page
      e.preventDefault();
      zoomRef.current(Math.exp(e.deltaY * 0.004), p.timeAt(e.offsetX, rangeRef.current));
    };
    canvas.addEventListener("wheel", wheel, { passive: false });
    return () => {
      canvas.removeEventListener("wheel", wheel);
      p.dispose();
    };
  }, []);

  useEffect(() => {
    const draw = () => {
      const colors = palette();
      plot.current?.draw({
        ...range,
        cursor,
        minSpan: group.minSpan,
        traces: lines.map((l, i) => ({
          ...l,
          color: colors[i] as string,
          start: 0,
          end: l.t.length,
        })),
        marks: info.events
          .filter((e) => e.channel === null || group.match(e.channel))
          .map((e) => ({ from: e.start_s, to: e.end_s, color: COLORS[e.kind] })),
      });
    };
    draw();
    const observer = new ResizeObserver(draw);
    observer.observe(axes.current as HTMLCanvasElement);
    return () => observer.disconnect();
  }, [lines, range, cursor, group, info]);

  const units = new Set(names.map((n) => info.units[n]));
  const unit = units.size === 1 ? [...units][0] : group.unit;
  // The bucket under the cursor, for the readout.
  const next = data.t.findIndex((t) => t > cursor);
  const at = next < 0 ? data.t.length - 1 : Math.max(0, next - 1);
  const read = (n: string) => {
    const c = data.channels[n];
    if (!c || at < 0) return "";
    const own = info.units[n] === unit ? "" : ` ${info.units[n]}`;
    return `${format(Number((((c.min[at] ?? 0) + (c.max[at] ?? 0)) / 2).toFixed(2)))}${own}`;
  };
  const scrub = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.buttons & 1 && plot.current) {
      props.onCursor(plot.current.timeAt(e.nativeEvent.offsetX, range));
    }
  };
  return (
    <figure>
      <figcaption>
        <strong>
          {group.title} <span className="soft">{unit}</span>
        </strong>
        <Legend names={names} notes={read} />
      </figcaption>
      <div className="canvas">
        <canvas ref={traces} className="traces" />
        <canvas
          ref={axes}
          className="axes scrub"
          role="img"
          aria-label={`Recorded ${group.title}`}
          onPointerDown={(e) => {
            e.currentTarget.setPointerCapture(e.pointerId);
            scrub(e);
          }}
          onPointerMove={scrub}
        />
      </div>
    </figure>
  );
}
