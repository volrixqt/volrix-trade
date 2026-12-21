"use client";

import { useEffect, useMemo, useState, type PointerEvent } from "react";

import { api, toApiError } from "@/lib/api";
import { NEAREST, change, expiryLabel, straddleId, useTicker, type TickerStraddle } from "@/lib/ticker";
import { usePolling } from "@/lib/use-polling";

import { Segmented, priceText, tone, useWidth } from "./mtm-chart";
import { ExpirySelect, UnderlyingChooser, type Universe } from "./ticker-pickers";

type Range = "1D" | "5D";
type StraddleRow = { minute: number; close: number | null; strike: number | null; live?: boolean };
type PriceRow = { minute: number; close: number };
type Point = { minute: number; straddle: number | null; strike: number | null; spot: number | null; live: boolean };

const HEIGHT = 300;
const PAD = { top: 14, right: 64, bottom: 26, left: 58 };
const MINUTE = 60_000;
const LIMIT = 3000;

const istTime = new Intl.DateTimeFormat("en-IN", {
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
  timeZone: "Asia/Kolkata",
});
const istDay = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", timeZone: "Asia/Kolkata" });

function dayOf(minute: number): string {
  return new Date(minute + 330 * MINUTE).toISOString().slice(0, 10);
}

function scale(values: number[]): { low: number; high: number; ticks: number[] } {
  if (values.length === 0) return { low: 0, high: 1, ticks: [] };
  let low = Math.min(...values);
  let high = Math.max(...values);
  if (high - low < 1e-9) {
    low -= 1;
    high += 1;
  }
  const raw = (high - low) / 4;
  const power = 10 ** Math.floor(Math.log10(raw));
  const unit = raw / power;
  const step = (unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 2.5 ? 2.5 : unit <= 5 ? 5 : 10) * power;
  low = Math.floor(low / step) * step;
  high = Math.ceil(high / step) * step;
  const ticks = [];
  for (let value = low; value <= high + step / 2; value += step) ticks.push(Number(value.toFixed(6)));
  return { low, high, ticks };
}

function path(
  points: Point[],
  pick: (point: Point) => number | null,
  x: (index: number) => number,
  y: (value: number) => number,
) {
  let out = "";
  let open = false;
  points.forEach((point, index) => {
    const value = pick(point);
    if (value === null) {
      open = false;
      return;
    }
    out += `${open ? "L" : "M"}${x(index).toFixed(1)},${y(value).toFixed(1)}`;
    open = true;
  });
  return out;
}

function Plot({ points, multiDay, showSpot }: { points: Point[]; multiDay: boolean; showSpot: boolean }) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  const inner = Math.max(10, width - PAD.left - PAD.right);
  const straddles = points.map((p) => p.straddle).filter((v): v is number => v !== null);
  const spots = points.map((p) => p.spot).filter((v): v is number => v !== null);
  const left = scale(straddles);
  const right = scale(spots);
  const x = (index: number) => PAD.left + (points.length <= 1 ? inner / 2 : (index / (points.length - 1)) * inner);
  const yLeft = (value: number) =>
    PAD.top + (1 - (value - left.low) / (left.high - left.low)) * (HEIGHT - PAD.top - PAD.bottom);
  const yRight = (value: number) =>
    PAD.top + (1 - (value - right.low) / (right.high - right.low)) * (HEIGHT - PAD.top - PAD.bottom);

  const labels = useMemo(() => {
    const out: { index: number; text: string }[] = [];
    if (points.length === 0) return out;
    const every = Math.max(1, Math.ceil(points.length / Math.max(2, Math.floor(inner / 90))));
    points.forEach((point, index) => {
      const newDay = index > 0 && dayOf(point.minute) !== dayOf(points[index - 1].minute);
      if (newDay && multiDay) out.push({ index, text: istDay.format(point.minute) });
      else if (index % every === 0 && !multiDay) out.push({ index, text: istTime.format(point.minute) });
    });
    if (multiDay && out.length === 0) out.push({ index: 0, text: istDay.format(points[0].minute) });
    return out;
  }, [points, inner, multiDay]);

  const switches = points
    .map((point, index) => ({ point, index }))
    .filter(
      ({ point, index }) =>
        index > 0 &&
        point.strike !== null &&
        points[index - 1].strike !== null &&
        point.strike !== points[index - 1].strike,
    );

  function onMove(event: PointerEvent<SVGSVGElement>) {
    if (points.length === 0) return;
    const box = event.currentTarget.getBoundingClientRect();
    const at = ((event.clientX - box.left - PAD.left) / inner) * (points.length - 1);
    setHover(Math.max(0, Math.min(points.length - 1, Math.round(at))));
  }

  const shown = hover !== null ? points[hover] : null;
  const last = points[points.length - 1];
  return (
    <div ref={ref} className="sc-plot">
      {width > 0 && (
        <svg
          width={width}
          height={HEIGHT}
          role="img"
          aria-label="ATM straddle price over time"
          onPointerMove={onMove}
          onPointerLeave={() => setHover(null)}
        >
          {left.ticks.map((tick) => (
            <g key={`l${tick}`}>
              <line className="sc-grid" x1={PAD.left} x2={PAD.left + inner} y1={yLeft(tick)} y2={yLeft(tick)} />
              <text className="sc-axis" x={PAD.left - 6} y={yLeft(tick) + 4} textAnchor="end">
                {priceText(tick)}
              </text>
            </g>
          ))}
          {showSpot &&
            right.ticks.map((tick) => (
              <text key={`r${tick}`} className="sc-axis sc-axis-spot" x={PAD.left + inner + 6} y={yRight(tick) + 4}>
                {priceText(tick, 0)}
              </text>
            ))}
          {labels.map((label) => (
            <text key={`x${label.index}`} className="sc-axis" x={x(label.index)} y={HEIGHT - 8} textAnchor="middle">
              {label.text}
            </text>
          ))}
          {showSpot && spots.length > 0 && <path className="sc-spot" d={path(points, (p) => p.spot, x, yRight)} />}
          <path className="sc-line" d={path(points, (p) => p.straddle, x, yLeft)} />
          {switches.map(({ point, index }) => (
            <circle
              key={`s${index}`}
              className="sc-switch"
              cx={x(index)}
              cy={yLeft(point.straddle ?? left.low)}
              r={2.6}
            >
              <title>{`Strike moved to ${priceText(point.strike ?? 0)} at ${istTime.format(point.minute)}`}</title>
            </circle>
          ))}
          {last?.live && last.straddle !== null && (
            <circle className="sc-live" cx={x(points.length - 1)} cy={yLeft(last.straddle)} r={3.5} />
          )}
          {shown && hover !== null && (
            <line className="sc-cursor" x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={HEIGHT - PAD.bottom} />
          )}
        </svg>
      )}
      {shown && hover !== null && (
        <div className="sc-tip" style={{ left: Math.min(Math.max(x(hover) - 80, 0), Math.max(0, width - 170)) }}>
          <strong>
            {multiDay ? `${istDay.format(shown.minute)} · ` : ""}
            {istTime.format(shown.minute)}
            {shown.live ? " · live" : ""}
          </strong>
          <span>Straddle {shown.straddle === null ? "–" : priceText(shown.straddle)}</span>
          <span>Strike {shown.strike === null ? "–" : priceText(shown.strike)}</span>
          {showSpot && <span>Underlying {shown.spot === null ? "–" : priceText(shown.spot)}</span>}
        </div>
      )}
    </div>
  );
}

export function StraddleChart({
  initial,
  universe,
  onClose,
}: {
  initial: TickerStraddle;
  universe: Universe | undefined;
  onClose: () => void;
}) {
  const [spec, setSpec] = useState(initial);
  const [range, setRange] = useState<Range>("1D");
  const [showSpot, setShowSpot] = useState(true);
  const [rows, setRows] = useState<StraddleRow[] | null>(null);
  const [spotRows, setSpotRows] = useState<PriceRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const ticker = useTicker([], [spec]);
  const live = ticker.straddles[straddleId(spec)];
  const expiry = live?.expiry;
  const spotKey = live?.spot_key ?? null;

  useEffect(() => {
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [onClose]);

  const [version, setVersion] = useState(0);
  usePolling(() => setVersion((value) => value + 1), 60_000);

  useEffect(() => {
    if (!expiry) return;
    let active = true;
    const params = new URLSearchParams({
      underlying: spec.underlying,
      segment: spec.segment,
      expiry,
      limit: String(LIMIT),
    });
    api<{ candles: StraddleRow[] }>(`/candles/straddle?${params.toString()}`).then(
      (data) => {
        if (!active) return;
        setRows(data.candles);
        setError(null);
      },
      (reason: unknown) => active && setError(toApiError(reason, "Couldn't load the straddle candles.").message),
    );
    return () => {
      active = false;
    };
  }, [spec.underlying, spec.segment, expiry, version]);

  useEffect(() => {
    if (!spotKey) return;
    let active = true;
    api<{ candles: PriceRow[] }>(`/candles?key=${encodeURIComponent(spotKey)}&limit=${LIMIT}`).then(
      (data) => active && setSpotRows(data.candles),
      () => active && setSpotRows([]),
    );
    return () => {
      active = false;
    };
  }, [spotKey, version]);

  const points = useMemo(() => {
    const stored = (rows ?? []).filter((row) => row.close !== null);
    if (stored.length === 0 && live?.price === undefined) return [];
    const days = [...new Set(stored.map((row) => dayOf(row.minute)))];
    const keep = new Set(days.slice(range === "1D" ? -1 : -5));
    const spotBy = new Map(spotRows.map((row) => [row.minute, row.close]));
    const out: Point[] = stored
      .filter((row) => keep.has(dayOf(row.minute)))
      .map((row) => ({
        minute: row.minute,
        straddle: row.close,
        strike: row.strike,
        spot: spotBy.get(row.minute) ?? null,
        live: false,
      }));
    if (live?.price !== undefined && live.ts !== undefined) {
      const minute = Math.floor(live.ts / MINUTE) * MINUTE;
      const lastMinute = out.length ? out[out.length - 1].minute : -Infinity;
      if (minute > lastMinute && (out.length === 0 || range === "5D" || dayOf(minute) === dayOf(lastMinute)))
        out.push({ minute, straddle: live.price, strike: live.strike ?? null, spot: live.spot ?? null, live: true });
    }
    return out;
  }, [rows, spotRows, live, range]);

  const multiDay = points.length > 0 && dayOf(points[0].minute) !== dayOf(points[points.length - 1].minute);
  const moved = change(live?.price, live?.open);
  const spotMoved = change(live?.spot, live?.spot_prev_close);

  return (
    <div className="db-scrim" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <div className="db-dialog sc" role="dialog" aria-modal="true" aria-labelledby="sc-title">
        <header className="sc-head">
          <h2 id="sc-title">
            {spec.underlying} ATM straddle <span className="db-muted">{expiryLabel(expiry ?? spec.expiry)}</span>
          </h2>
          <button type="button" className="sc-close" aria-label="Close" onClick={onClose}>
            ×
          </button>
        </header>
        <div className="sc-tools">
          <UnderlyingChooser
            universe={universe}
            value={spec}
            className="tk-underlying sc-underlying"
            label={spec.underlying}
            onPick={(choice) => {
              setSpec({ ...choice, expiry: NEAREST });
              setRows(null);
              setSpotRows([]);
            }}
          />
          <ExpirySelect
            universe={universe}
            value={spec}
            label="Expiry"
            onChange={(expiry) => {
              setSpec({ ...spec, expiry });
              setRows(null);
            }}
          />
          <Segmented<Range>
            label="Range"
            value={range}
            options={[
              { id: "1D", label: "1D" },
              { id: "5D", label: "5D" },
            ]}
            onChange={setRange}
          />
          <label className="sc-toggle">
            <input type="checkbox" checked={showSpot} onChange={(event) => setShowSpot(event.target.checked)} />
            Underlying
          </label>
        </div>
        <dl className="sc-figures">
          <div>
            <dt>Straddle</dt>
            <dd className="sc-big">{live?.price === undefined ? "–" : priceText(live.price)}</dd>
            {moved && (
              <dd className="tk-change" data-tone={tone(moved.amount)}>
                {moved.amount >= 0 ? "+" : "−"}
                {priceText(Math.abs(moved.amount))} ({Math.abs(moved.percent).toFixed(2)}%) since the first minute
              </dd>
            )}
          </div>
          <div>
            <dt>Strike</dt>
            <dd>{live?.strike === undefined ? "–" : priceText(live.strike)}</dd>
            {live?.ce !== undefined && (
              <dd className="db-muted">
                CE {priceText(live.ce)} + PE {priceText(live.pe ?? 0)}
              </dd>
            )}
          </div>
          <div>
            <dt>Underlying</dt>
            <dd>{live?.spot === undefined || live?.spot === null ? "–" : priceText(live.spot)}</dd>
            {spotMoved && (
              <dd className="tk-change" data-tone={tone(spotMoved.amount)}>
                {spotMoved.amount >= 0 ? "+" : "−"}
                {Math.abs(spotMoved.percent).toFixed(2)}%
              </dd>
            )}
          </div>
        </dl>
        {live?.error ? (
          <p className="db-dialog-error" role="alert">
            {live.error}
          </p>
        ) : error ? (
          <p className="db-dialog-error" role="alert">
            {error}
          </p>
        ) : !expiry || rows === null ? (
          <p className="db-muted sc-empty">Loading…</p>
        ) : points.length === 0 ? (
          <p className="db-muted sc-empty">No straddle minutes for this expiry yet.</p>
        ) : (
          <Plot points={points} multiDay={multiDay} showSpot={showSpot} />
        )}
        <p className="db-muted sc-note">
          Closed minutes from the Greeks step; the last point moves with every tick. Dots mark a change of ATM strike.
        </p>
      </div>
    </div>
  );
}
