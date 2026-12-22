import { StrictMode, useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { type BenchState, type Command, type Info, message, request } from "./api";
import { Calibrate } from "./calibrate";
import { Controls, LivePlots } from "./live";
import { Replay } from "./replay";
import { TelemetryBuffer } from "./telemetry";
import "./style.css";

const KEEP_S = 12;
const TABS = ["Live", "Replay", "Calibrate"] as const;
const LINK = { connected: "Connected", connecting: "Connecting…", disconnected: "Disconnected" };

function App() {
  const [info, setInfo] = useState<Info | null>(null);
  const [buffer, setBuffer] = useState<TelemetryBuffer | null>(null);
  const [state, setState] = useState<BenchState | null>(null);
  const [online, setOnline] = useState(false);
  const [toast, setToast] = useState("");
  const [tab, setTab] = useState<(typeof TABS)[number]>("Live");
  const socket = useRef<WebSocket | null>(null);

  useEffect(() => {
    let closed = false;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const open = async () => {
      try {
        const next = await request<Info>("/api/info");
        if (closed) return;
        const store = new TelemetryBuffer(next.channels.length, next.rate_hz * KEEP_S);
        const ws = new WebSocket(`${location.origin.replace(/^http/, "ws")}/ws`);
        ws.binaryType = "arraybuffer";
        socket.current = ws;
        setInfo(next);
        setBuffer(store);
        ws.onopen = () => setOnline(true);
        ws.onmessage = (e: MessageEvent<ArrayBuffer | string>) => {
          if (typeof e.data !== "string") {
            store.push(e.data);
            return;
          }
          const data = JSON.parse(e.data) as
            | ({ type: "state" } & BenchState)
            | { type: "error"; message: string };
          if (data.type === "state") setState(data);
          else setToast(data.message);
        };
        ws.onclose = () => {
          setOnline(false);
          if (!closed) retry = setTimeout(open, 1000);
        };
      } catch {
        setOnline(false);
        if (!closed) retry = setTimeout(open, 1000);
      }
    };
    void open();
    return () => {
      closed = true;
      clearTimeout(retry);
      socket.current?.close();
    };
  }, []);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(""), 5000);
    return () => clearTimeout(timer);
  }, [toast]);

  const send = useCallback((command: Command) => {
    // Never queued: a motion command sent late is worse than one not sent.
    if (socket.current?.readyState === WebSocket.OPEN) {
      socket.current.send(JSON.stringify(command));
    } else if (command.type !== "stop") {
      setToast("Not sent: the console lost its server. Use the hardware E-stop.");
    }
  }, []);
  const call = (url: string, body?: unknown) =>
    request(url, "POST", body).catch((e: unknown) => setToast(message(e)));

  if (!info || !buffer || !state) {
    return <p className="loading">Waiting for the bench server…</p>;
  }
  const estop = state.estop_pressed
    ? "E-stop button pressed"
    : state.estop_latched
      ? "E-stop tripped"
      : "E-stop clear";
  const connected = online && state.connection === "connected";
  return (
    <>
      <header>
        <h1>KinemaBench</h1>
        <nav>
          {TABS.map((t) => (
            <button
              type="button"
              key={t}
              aria-current={t === tab ? "page" : undefined}
              onClick={() => setTab(t)}
            >
              {t}
            </button>
          ))}
        </nav>
        <p className="status">
          <span className={connected ? "good" : "bad"}>
            {online ? LINK[state.connection] : "Server lost"}
          </span>{" "}
          <span className="soft">
            {state.address}
            {connected && `, ${state.rate_hz.toFixed(0)} Hz`}
          </span>
          <br />
          <span className={state.estop_latched || state.estop_pressed ? "bad" : "soft"}>
            {connected ? estop : "E-stop state unknown"}
          </span>
          {state.armed && <strong className="armed"> Armed</strong>}
        </p>
        <button
          type="button"
          onClick={() =>
            call(state.connection === "disconnected" ? "/api/connect" : "/api/disconnect")
          }
        >
          {state.connection === "disconnected" ? "Connect" : "Disconnect"}
        </button>
        <button type="button" className="estop" onClick={() => send({ type: "estop" })}>
          E-stop
        </button>
      </header>
      <p className="notice" role="alert">
        {online ? state.notice : "The console lost its server. Trying again."}{" "}
        {toast !== state.notice && toast}
      </p>
      {tab === "Live" && (
        <main className="split live">
          <LivePlots info={info} buffer={buffer} state={state} />
          <div>
            <Controls
              info={info}
              state={state}
              send={send}
              record={(start, format) =>
                call(`/api/recording/${start ? `start?format=${format}` : "stop"}`)
              }
            />
            {state.sim && (
              <aside>
                <h2>Simulated rig</h2>
                <div className="buttons">
                  <button
                    type="button"
                    onClick={() => call("/api/sim", { estop_pressed: !state.sim?.estop_pressed })}
                  >
                    {state.sim.estop_pressed ? "Release E-stop button" : "Press E-stop button"}
                  </button>
                  <button type="button" onClick={() => call("/api/sim", { unplug: true })}>
                    Pull the cable
                  </button>
                </div>
              </aside>
            )}
          </div>
        </main>
      )}
      {tab === "Replay" && <Replay />}
      {tab === "Calibrate" && <Calibrate state={state} />}
    </>
  );
}

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
