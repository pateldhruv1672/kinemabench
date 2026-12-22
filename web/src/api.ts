export interface SensorState {
  name: string;
  calibrated: boolean;
  bias_counts: number;
  tare_n: number;
  nonlinearity: number | null;
  updated_at: string | null;
  points: { counts: number; load_n: number }[];
}

export interface BenchState {
  you: "holder" | "viewer";
  address: string;
  connection: "connected" | "connecting" | "disconnected";
  armed: boolean;
  controlled: boolean;
  estop_pressed: boolean;
  estop_latched: boolean;
  notice: string;
  axes: { position_mm: number; low_mm: number; high_mm: number }[];
  rate_hz: number;
  stats: { samples?: number; overflow?: number; sequence_lost?: number; bad_packets?: number };
  saturated: boolean[];
  recording: { name: string; samples: number; error: string | null } | null;
  sensors: SensorState[];
  sim: { estop_pressed: boolean; loads: number[] } | null;
}

export interface Info {
  channels: { name: string; unit: string }[];
  rate_hz: number;
  max_speed_mm_s: number;
  max_travel_mm: number;
}

export interface BenchEvent {
  kind: "contact" | "saturation" | "gap";
  channel: string | null;
  start_s: number;
  end_s: number;
  peak: number;
  detail: string;
}

export interface RecordingSummary {
  name: string;
  samples: number;
  start_s: number;
  end_s: number;
  units: Record<string, string>;
  events: BenchEvent[];
}

export interface WindowData {
  t: number[];
  channels: Record<string, { min: number[]; max: number[] }>;
}

export async function request<T>(url: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(url, {
    method,
    ...(body === undefined
      ? {}
      : { body: JSON.stringify(body), headers: { "content-type": "application/json" } }),
  });
  if (!response.ok) {
    const detail = await response.json().then(
      (e: { detail?: unknown }) => e.detail,
      () => null,
    );
    throw new Error(typeof detail === "string" ? detail : `Request failed (${response.status})`);
  }
  return (await response.json()) as T;
}

export const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

export type Command =
  | { type: "take" | "release" | "arm" | "disarm" | "stop" | "estop" | "reset" }
  | { type: "jog"; axis: number; velocity: number }
  | { type: "limits"; axis: number; low: number; high: number };
