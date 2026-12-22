import { useRef, useState } from "react";
import { type BenchState, message, request, type SensorState } from "./api";
import { label } from "./live";

export function Calibrate({ state }: { state: BenchState }) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [done, setDone] = useState("");
  const file = useRef<HTMLInputElement>(null);

  const run = async (what: string, action: () => Promise<unknown>) => {
    setBusy(what);
    setError("");
    setDone("");
    try {
      await action();
      setDone(`${what}: done`);
    } catch (e) {
      setError(`${what}: ${message(e)}`);
    } finally {
      setBusy("");
    }
  };
  const blocked =
    state.connection !== "connected"
      ? "Connect the device to calibrate it."
      : state.armed
        ? "Disarm the drives before calibrating."
        : "";
  return (
    <main className="calibrate">
      <div className="buttons">
        <a className="button" href="/api/calibration" download="calibration.json">
          Export JSON
        </a>
        <button type="button" disabled={state.armed} onClick={() => file.current?.click()}>
          Import JSON
        </button>
        <input
          ref={file}
          type="file"
          accept="application/json"
          hidden
          onChange={(e) => {
            const chosen = e.target.files?.[0];
            e.target.value = "";
            if (chosen) {
              void run("Import", async () =>
                request("/api/calibration", "PUT", JSON.parse(await chosen.text())),
              );
            }
          }}
        />
        <a href="/api/calibration/schema">Schema</a>
      </div>
      <p role="status" className={error ? "bad" : "soft"}>
        {error ||
          blocked ||
          (busy && `${busy}: hold still for one second`) ||
          done ||
          "Capture the bias unloaded, add at least two known loads, then fit."}
      </p>
      <div className="sensors">
        {state.sensors.map((s, i) => (
          <SensorCard
            key={s.name}
            sensor={s}
            index={i}
            load={state.sim?.loads[i] ?? null}
            disabled={busy !== "" || blocked !== ""}
            run={run}
          />
        ))}
      </div>
    </main>
  );
}

function SensorCard(props: {
  sensor: SensorState;
  index: number;
  load: number | null;
  disabled: boolean;
  run: (what: string, action: () => Promise<unknown>) => Promise<void>;
}) {
  const { sensor: s, index, disabled, run } = props;
  const [load, setLoad] = useState("0");
  const title = `${label(s.name)[0]?.toUpperCase()}${label(s.name).slice(1)}`;
  const post = (step: string, query = "", method = "POST") =>
    request(`/api/calibration/${step}?sensor=${index}${query}`, method);
  const hang = (value: number) =>
    request("/api/sim", "POST", { loads: [0, 1, 2, 3].map((i) => (i === index ? value : 0)) });
  return (
    <section>
      <h2>{title}</h2>
      <p className={s.calibrated ? "good" : "soft"}>
        {s.calibrated
          ? `Calibrated, ${((s.nonlinearity ?? 0) * 100).toFixed(2)}% nonlinearity`
          : "Not calibrated, reading raw counts"}
      </p>
      <p className="soft">
        Bias {s.bias_counts.toFixed(1)} counts, tare {s.tare_n.toFixed(2)} N
      </p>
      <div className="buttons">
        <button
          type="button"
          disabled={disabled}
          onClick={() => run(`${title} bias`, () => post("bias"))}
        >
          Capture bias
        </button>
        <button
          type="button"
          disabled={disabled || !s.calibrated}
          onClick={() => run(`${title} tare`, () => post("tare"))}
        >
          Tare
        </button>
      </div>
      <form
        className="limits"
        onSubmit={(e) => {
          e.preventDefault();
          void run(`${title} point`, () => post("point", `&load_n=${Number(load)}`));
        }}
      >
        <label>
          Load in N{" "}
          <input
            type="number"
            step="any"
            required
            value={load}
            onChange={(e) => setLoad(e.target.value)}
          />
        </label>
        <button type="submit" disabled={disabled}>
          Add point
        </button>
      </form>
      {props.load !== null && (
        <p className="soft">
          Simulated weight: {props.load} N{" "}
          <button
            type="button"
            className="link"
            onClick={() => run("Simulated weight", () => hang(Number(load)))}
          >
            hang {load || 0} N
          </button>
        </p>
      )}
      {s.points.length > 0 && (
        <>
          <table>
            <thead>
              <tr>
                <th>Load (N)</th>
                <th>Counts</th>
              </tr>
            </thead>
            <tbody>
              {s.points.map((p) => (
                <tr key={`${p.load_n} ${p.counts}`}>
                  <td>{p.load_n}</td>
                  <td>{p.counts.toFixed(1)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="buttons">
            <button
              type="button"
              className="primary"
              disabled={disabled || s.points.length < 2}
              onClick={() => run(`${title} fit`, () => post("fit"))}
            >
              Fit gain table
            </button>
            <button
              type="button"
              onClick={() => run(`${title} clear`, () => post("points", "", "DELETE"))}
            >
              Clear points
            </button>
          </div>
        </>
      )}
    </section>
  );
}
