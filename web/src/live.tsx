import { useEffect, useRef, useState } from "react";
import type { BenchState, Command, Info } from "./api";
import { Plot } from "./plot";
import type { TelemetryBuffer } from "./telemetry";

const WINDOW_S = 10;
const JOG_REPEAT_MS = 50;

export interface Group {
  title: string;
  unit: string;
  minSpan: number;
  match: (name: string) => boolean;
}
export const GROUPS: Group[] = [
  { title: "Position", unit: "mm", minSpan: 2, match: (n) => n.startsWith("position") },
  { title: "Force", unit: "N", minSpan: 2, match: (n) => n.startsWith("force") },
  { title: "Motor current", unit: "mA", minSpan: 60, match: (n) => n.startsWith("current") },
];

const LIGHT = ["#1f66d1", "#c2540a", "#0b7f73", "#8a3fb8"];
const DARK = ["#75aaff", "#ff9d5c", "#4ccfbf", "#cf93f5"];
export const palette = () =>
  window.matchMedia("(prefers-color-scheme: dark)").matches ? DARK : LIGHT;

/** "position_0_mm" to "axis 1", "force_2" to "force 3". */
export function label(name: string): string {
  const [kind, index] = name.split("_");
  return `${kind === "force" ? "force" : "axis"} ${Number(index) + 1}`;
}

export function Legend({ names, notes }: { names: string[]; notes?: (name: string) => string }) {
  const colors = palette();
  return (
    <span className="legend">
      {names.map((n, i) => (
        <span key={n}>
          <i style={{ background: colors[i] }} />
          {label(n)} {notes && <b>{notes(n)}</b>}
        </span>
      ))}
    </span>
  );
}

export function LivePlots(props: { info: Info; buffer: TelemetryBuffer; state: BenchState }) {
  const { info, buffer, state } = props;
  return (
    <div className="plots">
      {GROUPS.map((g) => (
        <LivePlot key={g.title} group={g} info={info} buffer={buffer} state={state} />
      ))}
    </div>
  );
}

function LivePlot(props: { group: Group; info: Info; buffer: TelemetryBuffer; state: BenchState }) {
  const { group, info, buffer, state } = props;
  const traces = useRef<HTMLCanvasElement>(null);
  const axes = useRef<HTMLCanvasElement>(null);
  const names = info.channels.map((c) => c.name).filter(group.match);

  useEffect(() => {
    const indexes = info.channels.flatMap((c, i) => (group.match(c.name) ? [i] : []));
    const plot = new Plot(traces.current as HTMLCanvasElement, axes.current as HTMLCanvasElement);
    let request = 0;
    const draw = () => {
      const colors = palette();
      const to = Math.max(buffer.latest, WINDOW_S);
      const start = buffer.indexOf(to - WINDOW_S);
      plot.draw({
        from: to - WINDOW_S,
        to,
        minSpan: group.minSpan,
        traces: indexes.map((c, i) => ({
          color: colors[i] as string,
          t: buffer.t,
          y: buffer.values[c] as Float32Array,
          start,
          end: buffer.length,
        })),
      });
      request = requestAnimationFrame(draw);
    };
    request = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(request);
      plot.dispose();
    };
  }, [group, info, buffer]);

  const raw = names.map((n) => state.sensors.some((s) => s.name === n && !s.calibrated));
  const allRaw = raw.every(Boolean);
  const note = (name: string) => {
    const sensor = state.sensors.findIndex((s) => s.name === name);
    if (sensor < 0) return "";
    if (state.saturated[sensor]) return "saturated";
    return raw[names.indexOf(name)] && !allRaw ? "raw counts" : "";
  };
  return (
    <figure>
      <figcaption>
        <strong>
          {group.title} <span className="soft">{allRaw ? "raw counts" : group.unit}</span>
        </strong>
        <Legend names={names} notes={note} />
      </figcaption>
      <div className="canvas">
        <canvas ref={traces} className="traces" />
        <canvas ref={axes} className="axes" role="img" aria-label={`Live ${group.title}`} />
      </div>
    </figure>
  );
}

export function Controls(props: {
  info: Info;
  state: BenchState;
  send: (c: Command) => void;
  record: (start: boolean, format: string) => void;
}) {
  const { info, state, send } = props;
  const [speed, setSpeed] = useState(20);
  const [format, setFormat] = useState("parquet");
  const mine = state.you === "holder";
  const online = state.connection === "connected";
  return (
    <aside>
      <section>
        <h2>Drives</h2>
        <div className="buttons">
          {mine ? (
            <button type="button" onClick={() => send({ type: "release" })}>
              Release control
            </button>
          ) : (
            <button
              type="button"
              className="primary"
              disabled={state.controlled}
              onClick={() => send({ type: "take" })}
            >
              Take control
            </button>
          )}
          {mine && state.estop_latched && (
            <button
              type="button"
              className="primary"
              disabled={state.estop_pressed}
              onClick={() => send({ type: "reset" })}
            >
              Reset E-stop
            </button>
          )}
          {mine && !state.estop_latched && (
            <button
              type="button"
              className={state.armed ? "" : "primary"}
              disabled={!online}
              onClick={() => send({ type: state.armed ? "disarm" : "arm" })}
            >
              {state.armed ? "Disarm" : "Arm"}
            </button>
          )}
        </div>
        {!mine && state.controlled && <p className="soft">Another window has control.</p>}
      </section>
      <section>
        <h2>Jog</h2>
        <label className="speed">
          Speed <output>{speed} mm/s</output>
          <input
            type="range"
            min={1}
            max={info.max_speed_mm_s}
            value={speed}
            onChange={(e) => setSpeed(Number(e.target.value))}
          />
        </label>
        {state.axes.map((axis, i) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: axes are fixed hardware positions
          <div className="axis" key={i}>
            <div className="readout">
              <span>Axis {i + 1}</span>
              <output>{online ? axis.position_mm.toFixed(2) : "--"} mm</output>
            </div>
            <Travel axis={axis} max={info.max_travel_mm} />
            <div className="buttons">
              {[-1, 1].map((sign) => (
                <JogButton
                  key={sign}
                  label={sign < 0 ? "Jog −" : "Jog +"}
                  name={`Hold to jog axis ${i + 1} ${sign < 0 ? "down" : "up"}`}
                  disabled={!state.armed || !mine}
                  onMove={() => send({ type: "jog", axis: i, velocity: sign * speed })}
                  onStop={() => send({ type: "stop" })}
                />
              ))}
            </div>
            <Limits
              key={`${axis.low_mm} ${axis.high_mm}`}
              axis={axis}
              disabled={!mine || state.armed}
              onSet={(low, high) => send({ type: "limits", axis: i, low, high })}
            />
          </div>
        ))}
      </section>
      <section>
        <h2>Recording</h2>
        {state.recording ? (
          <>
            <div className="buttons">
              <button type="button" className="primary" onClick={() => props.record(false, format)}>
                Stop recording
              </button>
            </div>
            <p className={state.recording.error ? "bad" : "soft"}>
              {state.recording.error ?? `${state.recording.samples.toLocaleString("en")} samples`}
            </p>
          </>
        ) : (
          <div className="buttons">
            <button type="button" disabled={!online} onClick={() => props.record(true, format)}>
              Record
            </button>
            <select
              aria-label="File format"
              value={format}
              onChange={(e) => setFormat(e.target.value)}
            >
              <option value="parquet">Parquet</option>
              <option value="hdf5">HDF5</option>
            </select>
          </div>
        )}
      </section>
      <p className="soft">
        {(state.stats.sequence_lost ?? 0).toLocaleString("en")} samples lost on the link,{" "}
        {(state.stats.bad_packets ?? 0).toLocaleString("en")} bad packets,{" "}
        {(state.stats.overflow ?? 0).toLocaleString("en")} overflowed
      </p>
    </aside>
  );
}

function Travel({ axis, max }: { axis: BenchState["axes"][number]; max: number }) {
  const at = (mm: number) => `${((mm + max) / (2 * max)) * 100}%`;
  return (
    <div className="travel" aria-hidden="true">
      <i
        className="allowed"
        style={{
          left: at(axis.low_mm),
          width: `${((axis.high_mm - axis.low_mm) / (2 * max)) * 100}%`,
        }}
      />
      <i className="here" style={{ left: at(axis.position_mm) }} />
    </div>
  );
}

/** Motion lasts only while held. The device also stops if these repeats dry up. */
function JogButton(props: {
  label: string;
  name: string;
  disabled: boolean;
  onMove: () => void;
  onStop: () => void;
}) {
  const timer = useRef<number | undefined>(undefined);
  const latest = useRef(props);
  latest.current = props;

  const stop = () => {
    if (timer.current === undefined) return;
    clearInterval(timer.current);
    timer.current = undefined;
    latest.current.onStop();
  };
  const start = () => {
    if (timer.current !== undefined || latest.current.disabled) return;
    latest.current.onMove();
    timer.current = window.setInterval(() => {
      if (latest.current.disabled) stop();
      else latest.current.onMove();
    }, JOG_REPEAT_MS);
  };
  // biome-ignore lint/correctness/useExhaustiveDependencies: stop() only reads refs
  useEffect(() => {
    window.addEventListener("blur", stop);
    document.addEventListener("visibilitychange", stop);
    return () => {
      window.removeEventListener("blur", stop);
      document.removeEventListener("visibilitychange", stop);
      stop();
    };
  }, []);

  const isPress = (key: string) => key === " " || key === "Enter";
  return (
    <button
      type="button"
      className="jog"
      disabled={props.disabled}
      aria-label={props.name}
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        start();
      }}
      onPointerUp={stop}
      onPointerCancel={stop}
      onLostPointerCapture={stop}
      onContextMenu={(e) => e.preventDefault()}
      onKeyDown={(e) => {
        if (isPress(e.key)) {
          e.preventDefault();
          start();
        }
      }}
      onKeyUp={(e) => isPress(e.key) && stop()}
      onBlur={stop}
    >
      {props.label}
    </button>
  );
}

function Limits(props: {
  axis: BenchState["axes"][number];
  disabled: boolean;
  onSet: (low: number, high: number) => void;
}) {
  const [low, setLow] = useState(String(props.axis.low_mm));
  const [high, setHigh] = useState(String(props.axis.high_mm));
  const changed = Number(low) !== props.axis.low_mm || Number(high) !== props.axis.high_mm;
  return (
    <form
      className="limits"
      onSubmit={(e) => {
        e.preventDefault();
        props.onSet(Number(low), Number(high));
      }}
    >
      <span>Limits</span>
      <input
        type="number"
        step="any"
        required
        aria-label="Lower limit in mm"
        value={low}
        disabled={props.disabled}
        onChange={(e) => setLow(e.target.value)}
      />
      <input
        type="number"
        step="any"
        required
        aria-label="Upper limit in mm"
        value={high}
        disabled={props.disabled}
        onChange={(e) => setHigh(e.target.value)}
      />
      <button type="submit" disabled={props.disabled || !changed}>
        Set
      </button>
    </form>
  );
}
