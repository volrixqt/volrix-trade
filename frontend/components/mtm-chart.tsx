"use client";

import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
  type RefObject,
} from "react";

import { formatCompactMoney, formatMoney } from "@/lib/monitor";
import {
  INTERVALS,
  dayLabel,
  elapsedLabel,
  istClock,
  type ChartData,
  type ChartLine,
  type MaKind,
  type MovingAverage,
  type PnlInterval,
  type PriceLine,
} from "@/lib/pnl";

import { Floating } from "./floating";

export type ChartType = "line" | "candles";
export type Average = { ma: MovingAverage; values: (number | null)[] };
export type Hover = { index: number; y: number | null };

const PRESETS = [9, 20, 50, 100];

export function axisMoney(value: number, currency: string): string {
  if (Math.abs(value) < 1e-9) return currency === "USD" ? "$0" : "₹0";
  return formatCompactMoney(value, currency, false)
    .replace(/\.00(?=[A-Za-z]*$)/, "")
    .replace(/(\.\d)0(?=[A-Za-z]*$)/, "$1");
}

const priceFormats = new Map<number, Intl.NumberFormat>();

export function priceText(value: number, digits = 2): string {
  let format = priceFormats.get(digits);
  if (!format) {
    format = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 0, maximumFractionDigits: digits });
    priceFormats.set(digits, format);
  }
  return format.format(value);
}

export function tone(value: number): "up" | "down" | "flat" {
  return value > 0 ? "up" : value < 0 ? "down" : "flat";
}

function niceStep(span: number, count: number): number {
  const raw = span / Math.max(1, count);
  const power = 10 ** Math.floor(Math.log10(raw));
  const unit = raw / power;
  return (unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 2.5 ? 2.5 : unit <= 5 ? 5 : 10) * power;
}

function minuteOfDay(at: string): number {
  return Math.floor((Date.parse(at) / 60_000 + 330) % 1440);
}

export function slotLabel(data: ChartData, index: number, interval: PnlInterval, long = false): string {
  if (data.elapsed) return elapsedLabel(index, interval);
  if (interval === "1d") return dayLabel(data.days[index], long ? "long" : "week");
  const multiDay = data.length > 0 && data.days[0] !== data.days[data.length - 1];
  return `${multiDay ? `${dayLabel(data.days[index], "week")} · ` : ""}${istClock(data.ats[index])}${long ? " IST" : ""}`;
}

type PriceScale = { y: (value: number) => number; ticks: number[]; digits: number; edge: number };

type Geometry = {
  width: number;
  height: number;
  left: number;
  right: number;
  top: number;
  bottom: number;
  slot: number;
  axis: number;
  x: (index: number) => number;
  y: (value: number) => number;
  value: (y: number) => number;
  ticks: number[];
  price: PriceScale | null;
};

function priceScale(price: PriceLine | null, top: number, bottom: number, edge: number): PriceScale | null {
  const values = (price?.values ?? []).filter((value): value is number => value !== null);
  if (values.length === 0) return null;
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  if (hi - lo < 1e-9) {
    const spread = Math.max(Math.abs(hi) * 0.001, 0.01);
    hi += spread;
    lo -= spread;
  }
  const pad = (hi - lo) * 0.12;
  hi += pad;
  lo -= pad;
  const step = niceStep(hi - lo, Math.max(2, Math.floor((bottom - top) / 56)));
  const ticks: number[] = [];
  for (let tick = Math.ceil(lo / step) * step; tick <= hi; tick += step) ticks.push(tick);
  const digits = step >= 1 ? 0 : step >= 0.1 ? 1 : 2;
  const scale = (bottom - top) / (hi - lo);
  return { y: (value) => bottom - (value - lo) * scale, ticks, digits, edge };
}

function geometry(
  data: ChartData,
  averages: Average[],
  type: ChartType,
  width: number,
  height: number,
  price: PriceLine | null,
): Geometry {
  const left = 8;
  const axis = width < 520 ? 58 : 68;
  const priceAxis = price ? (width < 520 ? 54 : 66) : 0;
  const right = width - axis - priceAxis;
  const top = price ? 30 : 22;
  const bottom = height - 28;
  let lo = 0;
  let hi = 0;
  for (const line of data.lines) {
    line.points.forEach((point) => {
      if (!point) return;
      lo = Math.min(lo, type === "candles" ? point.low : point.close);
      hi = Math.max(hi, type === "candles" ? point.high : point.close);
    });
  }
  for (const average of averages) {
    for (const value of average.values) {
      if (value === null) continue;
      lo = Math.min(lo, value);
      hi = Math.max(hi, value);
    }
  }
  if (hi - lo < 1e-9) {
    hi += 1;
    lo -= 1;
  }
  const pad = (hi - lo) * 0.12;
  hi += pad;
  lo -= pad;
  const step = niceStep(hi - lo, Math.max(2, Math.floor((bottom - top) / 56)));
  const ticks: number[] = [];
  for (let tick = Math.ceil(lo / step) * step; tick <= hi; tick += step)
    ticks.push(Math.abs(tick) < step / 1e6 ? 0 : tick);
  const slot = (right - left) / Math.max(1, data.length);
  const scale = (bottom - top) / (hi - lo);
  return {
    width,
    height,
    left,
    right,
    top,
    bottom,
    slot,
    axis,
    x: (index) => left + slot * (index + 0.5),
    y: (value) => bottom - (value - lo) * scale,
    value: (y) => lo + (bottom - y) / scale,
    ticks,
    price: priceScale(price, top, bottom, right + axis),
  };
}

type Tick = { index: number; label: string; strong: boolean };

function timeTicks(data: ChartData, g: Geometry, interval: PnlInterval): Tick[] {
  if (data.length === 0) return [];
  const room = Math.max(1, Math.floor((g.right - g.left) / 78));
  const size = INTERVALS.find((item) => item.id === interval)?.minutes ?? 1;
  if (data.elapsed) {
    if (interval === "1d") {
      const every = Math.max(1, Math.ceil(data.length / room));
      return data.days
        .map((_, index) => ({ index, label: elapsedLabel(index, interval), strong: false }))
        .filter((tick) => tick.index % every === 0);
    }
    const span = (data.length * size) / room;
    const step = [15, 30, 60, 120, 180, 240, 360, 480, 720, 1440].find((value) => value >= span) ?? 1440;
    const every = Math.max(1, Math.round(step / size));
    return data.days
      .map((_, index) => ({ index, label: elapsedLabel(index, interval), strong: false }))
      .filter((tick) => tick.index % every === 0);
  }
  if (interval === "1d") {
    const every = Math.max(1, Math.ceil(data.length / room));
    return data.days
      .map((day, index) => ({ index, label: dayLabel(day), strong: false }))
      .filter((tick) => tick.index % every === 0);
  }
  const starts: number[] = [];
  data.days.forEach((day, index) => {
    if (index === 0 || day !== data.days[index - 1]) starts.push(index);
  });
  if (starts.length > 1) {
    const every = Math.max(1, Math.ceil(starts.length / room));
    return starts
      .filter((_, position) => position % every === 0)
      .map((index) => ({ index, label: dayLabel(data.days[index], "week"), strong: true }));
  }
  const span = (data.length * size) / room;
  const step = [15, 30, 60, 120, 180, 240, 360, 480, 720].find((value) => value >= span) ?? 720;
  const out: Tick[] = [];
  data.ats.forEach((at, index) => {
    if (minuteOfDay(at) % step === 0) out.push({ index, label: istClock(at), strong: false });
  });
  return out;
}

function linePath(values: (number | null)[], g: Geometry): string {
  let path = "";
  let pen = false;
  values.forEach((value, index) => {
    if (value === null) {
      pen = false;
      return;
    }
    path += `${pen ? "L" : "M"}${g.x(index).toFixed(1)} ${g.y(value).toFixed(1)}`;
    pen = true;
  });
  return path;
}

function bandPath(line: ChartLine, days: string[], g: Geometry): string {
  let path = "";
  let run: number[] = [];
  const flush = () => {
    if (run.length > 1 && run.some((index) => (line.peaks[index] as number) > (line.values[index] as number))) {
      const top = run.map(
        (index, at) => `${at ? "L" : "M"}${g.x(index).toFixed(1)} ${g.y(line.peaks[index] as number).toFixed(1)}`,
      );
      const bottom = [...run]
        .reverse()
        .map((index) => `L${g.x(index).toFixed(1)} ${g.y(line.values[index] as number).toFixed(1)}`);
      path += `${top.join("")}${bottom.join("")}Z`;
    }
    run = [];
  };
  line.values.forEach((value, index) => {
    if (value === null || line.peaks[index] === null) {
      flush();
      return;
    }
    if (run.length && days[index] !== days[run[run.length - 1]]) flush();
    run.push(index);
  });
  flush();
  return path;
}

export function useWidth() {
  const ref = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    const observer = new ResizeObserver((entries) => {
      const next = Math.floor(entries[0]?.contentRect.width ?? 0);
      setWidth((current) => (current === next ? current : next));
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

export function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: { id: T; label: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <div className="mc-seg" role="radiogroup" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.id}
          type="button"
          role="radio"
          aria-checked={option.id === value}
          onClick={() => onChange(option.id)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export function useDismiss(
  open: boolean,
  box: RefObject<HTMLElement | null>,
  close: () => void,
  panel?: RefObject<HTMLElement | null>,
) {
  const latest = useRef(close);
  useEffect(() => {
    latest.current = close;
  });
  useEffect(() => {
    if (!open) return;
    const outside = (event: MouseEvent) => {
      const target = event.target as Node;
      if (box.current && !box.current.contains(target) && !panel?.current?.contains(target)) latest.current();
    };
    const escape = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        event.preventDefault();
        latest.current();
      }
    };
    document.addEventListener("mousedown", outside);
    document.addEventListener("keydown", escape, true);
    return () => {
      document.removeEventListener("mousedown", outside);
      document.removeEventListener("keydown", escape, true);
    };
  }, [open, box, panel]);
}

export function IndicatorMenu({
  onAdd,
  full,
  max,
  compact,
}: {
  onAdd: (kind: MaKind, period: number) => void;
  full: boolean;
  max: number;
  compact?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState<MaKind>("EMA");
  const [period, setPeriod] = useState("20");
  const box = useRef<HTMLDivElement | null>(null);
  const button = useRef<HTMLButtonElement | null>(null);
  const panel = useRef<HTMLDivElement | null>(null);
  const valid = Number.isInteger(Number(period)) && Number(period) >= 2 && Number(period) <= 500;
  useDismiss(open, box, () => setOpen(false), panel);

  function add(value: number) {
    onAdd(kind, value);
    setOpen(false);
  }

  return (
    <div className="mc-menu" ref={box}>
      <button
        ref={button}
        type="button"
        className={compact ? "mtm-ma-add" : "mc-add"}
        aria-expanded={open}
        aria-label={compact ? "Add a moving average" : undefined}
        disabled={full}
        title={full ? `Up to ${max} moving averages` : "Add a moving average"}
        onClick={() => setOpen((value) => !value)}
      >
        <span aria-hidden="true">+</span>
        {compact ? null : " MA"}
      </button>
      {open && (
        <Floating anchor={button} panel={panel} placement="below-end">
          {(style) => (
            <div className="mc-pop" role="dialog" aria-label="Add a moving average" ref={panel} style={style}>
              <Segmented
                label="Average"
                value={kind}
                options={[
                  { id: "SMA", label: "SMA" },
                  { id: "EMA", label: "EMA" },
                ]}
                onChange={setKind}
              />
              <div className="mc-presets">
                {PRESETS.map((value) => (
                  <button key={value} type="button" onClick={() => add(value)}>
                    {value}
                  </button>
                ))}
              </div>
              <form
                className="mc-period"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (valid) add(Number(period));
                }}
              >
                <label>
                  <span>Period</span>
                  <input
                    type="number"
                    inputMode="numeric"
                    min={2}
                    max={500}
                    value={period}
                    onChange={(event) => setPeriod(event.target.value)}
                  />
                </label>
                <button type="submit" className="button button-primary button-sm" disabled={!valid}>
                  Add
                </button>
              </form>
              <p className="mc-pop-note">Averages the close of each bar of the focused series.</p>
            </div>
          )}
        </Floating>
      )}
    </div>
  );
}

function shortLabel(label: string): string {
  return label.length > 9 ? `${label.slice(0, 8)}…` : label;
}

function Badge({
  x,
  y,
  width,
  text,
  color,
  price,
}: {
  x: number;
  y: number;
  width: number;
  text: string;
  color?: number;
  price?: boolean;
}) {
  return (
    <g className="mc-badge" data-color={color} data-price={price || undefined}>
      <rect x={x} y={y - 10} width={width} height={20} rx={5} />
      <text x={x + 6} y={y} dy="0.34em">
        {text}
      </text>
    </g>
  );
}

function TimeBadge({ x, y, g, text }: { x: number; y: number; g: Geometry; text: string }) {
  const width = text.length * 7 + 14;
  const left = Math.max(g.left, Math.min(g.right - width, x - width / 2));
  return (
    <g className="mc-badge">
      <rect x={left} y={y} width={width} height={20} rx={5} />
      <text x={left + width / 2} y={y + 10} dy="0.34em" textAnchor="middle">
        {text}
      </text>
    </g>
  );
}

function Flag({
  x,
  y,
  g,
  text,
  kind,
}: {
  x: number;
  y: number;
  g: Geometry;
  text: string;
  kind: "high" | "low" | "dd";
}) {
  const width = text.length * 6.1 + 14;
  const left = Math.max(g.left + 2, Math.min(g.right - width - 2, x - width / 2));
  const top = Math.max(2, Math.min(g.bottom - 20, y - 9));
  return (
    <g className="mc-flag" data-kind={kind}>
      <rect x={left} y={top} width={width} height={18} rx={9} />
      <text x={left + width / 2} y={top + 9} dy="0.34em" textAnchor="middle">
        {text}
      </text>
    </g>
  );
}

function spread(items: { key: string; y: number }[], top: number, bottom: number, gap = 21) {
  const sorted = [...items].sort((a, b) => a.y - b.y);
  for (let i = 1; i < sorted.length; i += 1) sorted[i].y = Math.max(sorted[i].y, sorted[i - 1].y + gap);
  const overflow = sorted.length ? sorted[sorted.length - 1].y - bottom : 0;
  if (overflow > 0) for (const item of sorted) item.y -= overflow;
  for (let i = 0; i < sorted.length; i += 1) sorted[i].y = Math.max(sorted[i].y, top + i * gap);
  return new Map(sorted.map((item) => [item.key, item.y]));
}

function Marks({
  line,
  g,
  currency,
  focused,
  single,
}: {
  line: ChartLine;
  g: Geometry;
  currency: string;
  focused: boolean;
  single: boolean;
}) {
  if (line.high < 0 || line.low < 0) return null;
  const high = line.values[line.high] as number;
  const low = line.values[line.low] as number;
  if (high - low < 1e-9) return null;
  const dd = line.drawdown;
  const merged = dd !== null && dd.trough === line.low;
  return (
    <g className="mc-marks-hl" data-color={single ? undefined : line.color} data-focus={focused || undefined}>
      <circle className="mc-hl" cx={g.x(line.high)} cy={g.y(high)} r={focused ? 3.6 : 2.6} />
      <circle className="mc-hl" cx={g.x(line.low)} cy={g.y(low)} r={focused ? 3.6 : 2.6} />
      {focused && (
        <>
          <Flag x={g.x(line.high)} y={g.y(high) - 15} g={g} kind="high" text={`High ${axisMoney(high, currency)}`} />
          <Flag
            x={g.x(line.low)}
            y={g.y(low) + 15}
            g={g}
            kind="low"
            text={`Low ${axisMoney(low, currency)}${merged && dd ? ` · DD ${axisMoney(-dd.amount, currency)}` : ""}`}
          />
          {dd && !merged && (
            <Flag
              x={g.x(dd.trough)}
              y={g.y(line.values[dd.trough] as number) + 15}
              g={g}
              kind="dd"
              text={`DD ${axisMoney(-dd.amount, currency)}`}
            />
          )}
        </>
      )}
    </g>
  );
}

export function MtmPlot({
  data,
  focus,
  type,
  interval,
  currency,
  averages,
  live,
  height,
  hover,
  onHover,
  animate,
  price = null,
}: {
  data: ChartData;
  focus: string | null;
  type: ChartType;
  interval: PnlInterval;
  currency: string;
  averages: Average[];
  live: boolean;
  height: number;
  hover: Hover | null;
  onHover: (value: Hover | null) => void;
  animate: string;
  price?: PriceLine | null;
}) {
  const uid = useId().replace(/:/g, "");
  const [ref, width] = useWidth();
  const chartHeight = width > 0 && width < 560 ? Math.min(height, 340) : height;
  const g = useMemo(
    () => geometry(data, averages, type, Math.max(width, 1), chartHeight, price),
    [data, averages, type, width, chartHeight, price],
  );
  const scale = g.price;
  const priceShown = price && scale ? price : null;
  const ticks = useMemo(() => timeTicks(data, g, interval), [data, g, interval]);
  const single = data.lines.length === 1;
  const focused = data.lines.find((line) => line.key === focus) ?? data.lines[0];
  const zero = g.y(0);
  const dayStarts =
    interval === "1d" || data.elapsed
      ? []
      : data.days.flatMap((day, index) => (index > 0 && day !== data.days[index - 1] ? [index] : []));
  const ordered = [...data.lines.filter((line) => line !== focused), ...(focused ? [focused] : [])];
  const badges = spread(
    data.lines
      .filter((line) => line.last >= 0)
      .map((line) => ({ key: line.key, y: g.y(line.values[line.last] as number) })),
    g.top - 10,
    g.bottom + 10,
  );
  const band = focused ? bandPath(focused, data.days, g) : "";
  const dd = focused?.drawdown ?? null;

  function pick(event: PointerEvent<SVGRectElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    const px = event.clientX - box.left + g.left;
    const py = event.clientY - box.top + g.top;
    const index = Math.max(0, Math.min(data.length - 1, Math.floor((px - g.left) / g.slot)));
    onHover({ index, y: py });
  }

  function key(event: KeyboardEvent<SVGRectElement>) {
    if (data.length === 0) return;
    const current = hover?.index ?? data.length - 1;
    const jump = event.shiftKey ? 10 : 1;
    if (event.key === "ArrowLeft") onHover({ index: Math.max(0, current - jump), y: null });
    else if (event.key === "ArrowRight") onHover({ index: Math.min(data.length - 1, current + jump), y: null });
    else if (event.key === "Home") onHover({ index: 0, y: null });
    else if (event.key === "End") onHover({ index: data.length - 1, y: null });
    else if (event.key === "Escape") onHover(null);
    else return;
    event.preventDefault();
  }

  const shown = hover && hover.index < data.length ? hover : null;
  const focusValue = shown && focused ? focused.values[shown.index] : null;
  const crossY =
    shown && shown.y !== null
      ? Math.max(g.top, Math.min(g.bottom, shown.y))
      : focusValue !== null
        ? g.y(focusValue)
        : null;
  const bodyWidth = Math.max(1, Math.min(14, g.slot * 0.64));

  return (
    <div className="mc-stage" ref={ref} style={{ height: chartHeight }}>
      {width > 0 && (
        <svg
          className="mc-svg"
          width={width}
          height={chartHeight}
          viewBox={`0 0 ${width} ${chartHeight}`}
          role="img"
          aria-label="MTM chart"
        >
          <defs>
            <linearGradient id={`${uid}-up`} gradientUnits="userSpaceOnUse" x1="0" y1={g.top} x2="0" y2={zero}>
              <stop offset="0" className="mc-stop-up" stopOpacity="0.3" />
              <stop offset="1" className="mc-stop-up" stopOpacity="0.02" />
            </linearGradient>
            <linearGradient id={`${uid}-down`} gradientUnits="userSpaceOnUse" x1="0" y1={zero} x2="0" y2={g.bottom}>
              <stop offset="0" className="mc-stop-down" stopOpacity="0.02" />
              <stop offset="1" className="mc-stop-down" stopOpacity="0.3" />
            </linearGradient>
            <clipPath id={`${uid}-above`}>
              <rect x={0} y={0} width={width} height={Math.max(0, zero)} />
            </clipPath>
            <clipPath id={`${uid}-below`}>
              <rect x={0} y={zero} width={width} height={Math.max(0, chartHeight - zero)} />
            </clipPath>
            <clipPath id={`${uid}-plot`}>
              <rect x={g.left} y={g.top - 6} width={g.right - g.left} height={g.bottom - g.top + 12} />
            </clipPath>
            {dd && (
              <clipPath id={`${uid}-dd`}>
                <rect
                  x={g.x(dd.peak)}
                  y={g.top - 6}
                  width={Math.max(0, g.x(dd.trough) - g.x(dd.peak))}
                  height={g.bottom - g.top + 12}
                />
              </clipPath>
            )}
          </defs>

          <g className="mc-grid">
            {g.ticks.map((tick) => (
              <line key={tick} x1={g.left} x2={g.right} y1={g.y(tick)} y2={g.y(tick)} />
            ))}
            {dayStarts.map((index) => (
              <line
                key={`d${index}`}
                className="mc-day"
                x1={g.left + g.slot * index}
                x2={g.left + g.slot * index}
                y1={g.top}
                y2={g.bottom}
              />
            ))}
            {data.gaps.map((index) => (
              <line
                key={`g${index}`}
                className="mc-gap"
                x1={g.left + g.slot * index}
                x2={g.left + g.slot * index}
                y1={g.top}
                y2={g.bottom}
              >
                <title>Time without changes skipped</title>
              </line>
            ))}
          </g>

          <g className="mc-axis mc-axis-y">
            {g.ticks.map((tick) => (
              <text key={tick} x={g.right + 8} y={g.y(tick)} dy="0.32em">
                {axisMoney(tick, currency)}
              </text>
            ))}
          </g>
          {priceShown && scale && (
            <g className="mc-axis mc-axis-price">
              <line className="mc-axis-rule" x1={scale.edge} x2={scale.edge} y1={g.top} y2={g.bottom} />
              <text className="mc-axis-name" x={g.right + 8} y={g.top - 14}>
                MTM
              </text>
              <text className="mc-axis-name" data-price="" x={scale.edge + 7} y={g.top - 14}>
                {shortLabel(priceShown.label)}
              </text>
              {scale.ticks.map((tick) => (
                <text key={tick} x={scale.edge + 7} y={scale.y(tick)} dy="0.32em">
                  {priceText(tick, scale.digits)}
                </text>
              ))}
            </g>
          )}
          <g className="mc-axis mc-axis-x">
            {ticks.map((tick) => (
              <text
                key={`${tick.index}-${tick.label}`}
                x={tick.strong ? g.left + g.slot * tick.index + 4 : g.x(tick.index)}
                y={g.bottom + 18}
                textAnchor={tick.strong ? "start" : "middle"}
                data-strong={tick.strong || undefined}
              >
                {tick.label}
              </text>
            ))}
          </g>

          <line className="mc-zero" x1={g.left} x2={g.right} y1={zero} y2={zero} />

          <g clipPath={`url(#${uid}-plot)`} key={animate} className="mc-marks">
            {band && (
              <g className="mc-band">
                <path d={band} />
                {dd && <path className="mc-band-max" d={band} clipPath={`url(#${uid}-dd)`} />}
              </g>
            )}
            {single && type === "candles" && focused ? (
              <g className="mc-candles">
                {focused.points.map((bar, index) => {
                  if (!bar) return null;
                  const x = g.x(index);
                  const up = bar.close >= bar.open;
                  const top = g.y(Math.max(bar.open, bar.close));
                  const size = Math.max(1, Math.abs(g.y(bar.open) - g.y(bar.close)));
                  return (
                    <g key={bar.at} data-tone={bar.filled ? "flat" : up ? "up" : "down"}>
                      <line x1={x} x2={x} y1={g.y(bar.high)} y2={g.y(bar.low)} />
                      {g.slot >= 3 && (
                        <rect
                          x={x - bodyWidth / 2}
                          y={top}
                          width={bodyWidth}
                          height={size}
                          rx={bodyWidth > 5 ? 1.5 : 0}
                        />
                      )}
                    </g>
                  );
                })}
              </g>
            ) : single && focused ? (
              <SingleLine line={focused} g={g} uid={uid} zero={zero} />
            ) : (
              ordered.map((line) => (
                <path
                  key={line.key}
                  className="mc-sline"
                  data-color={line.color}
                  data-focus={line === focused || undefined}
                  d={linePath(line.values, g)}
                  pathLength={1}
                />
              ))
            )}
            {averages.map((item) => (
              <path key={item.ma.id} className="mc-ma" data-color={item.ma.color} d={linePath(item.values, g)} />
            ))}
            {priceShown && scale && (
              <path className="mc-price" d={linePath(priceShown.values, { ...g, y: scale.y })} />
            )}
          </g>

          {dd && focused && (
            <line
              className="mc-dd-drop"
              x1={g.x(dd.trough)}
              x2={g.x(dd.trough)}
              y1={g.y(focused.values[dd.peak] as number)}
              y2={g.y(focused.values[dd.trough] as number)}
            />
          )}
          {type === "line" &&
            ordered.map((line) => (
              <Marks key={line.key} line={line} g={g} currency={currency} focused={line === focused} single={single} />
            ))}

          {data.lines.map((line) => {
            if (line.last < 0) return null;
            const value = line.values[line.last] as number;
            const lineTone = tone(value);
            return (
              <g
                key={line.key}
                className="mc-last"
                data-tone={single ? lineTone : undefined}
                data-color={single ? undefined : line.color}
              >
                {single && <line className="mc-last-guide" x1={g.left} x2={g.right} y1={g.y(value)} y2={g.y(value)} />}
                {type === "line" && (
                  <>
                    {live && line === focused && (
                      <circle className="mc-pulse" cx={g.x(line.last)} cy={g.y(value)} r={4} />
                    )}
                    <circle className="mc-last-dot" cx={g.x(line.last)} cy={g.y(value)} r={3.2} />
                  </>
                )}
                <Badge
                  x={g.right + 2}
                  y={badges.get(line.key) ?? g.y(value)}
                  width={g.axis - 4}
                  text={axisMoney(value, currency)}
                  color={single ? undefined : line.color}
                />
              </g>
            );
          })}

          {priceShown && scale && priceShown.last >= 0 && (
            <g className="mc-last mc-last-price">
              <circle className="mc-last-dot" cx={g.x(priceShown.last)} cy={scale.y(priceShown.values[priceShown.last] as number)} r={2.6} />
              <Badge
                x={scale.edge + 2}
                y={scale.y(priceShown.values[priceShown.last] as number)}
                width={g.width - scale.edge - 4}
                text={priceText(priceShown.values[priceShown.last] as number, scale.digits)}
                price
              />
            </g>
          )}

          {shown && (
            <g className="mc-cross">
              <line x1={g.x(shown.index)} x2={g.x(shown.index)} y1={g.top} y2={g.bottom} />
              {single && crossY !== null && <line x1={g.left} x2={g.right} y1={crossY} y2={crossY} />}
              {type === "line" &&
                data.lines.map((line) => {
                  const value = line.values[shown.index];
                  if (value === null) return null;
                  return (
                    <circle
                      key={line.key}
                      className="mc-cross-dot"
                      data-tone={single ? tone(value) : undefined}
                      data-color={single ? undefined : line.color}
                      cx={g.x(shown.index)}
                      cy={g.y(value)}
                      r={4.5}
                    />
                  );
                })}
              {type === "line" && priceShown && scale && priceShown.values[shown.index] !== null && (
                <circle
                  className="mc-cross-dot mc-cross-price"
                  cx={g.x(shown.index)}
                  cy={scale.y(priceShown.values[shown.index] as number)}
                  r={3.5}
                />
              )}
              {single && crossY !== null && (
                <g className="mc-cross-badge">
                  <Badge
                    x={g.right + 2}
                    y={crossY}
                    width={g.axis - 4}
                    text={axisMoney(g.value(crossY), currency)}
                  />
                </g>
              )}
              <g className="mc-cross-badge">
                <TimeBadge x={g.x(shown.index)} y={g.bottom + 4} g={g} text={slotLabel(data, shown.index, interval)} />
              </g>
            </g>
          )}

          <rect
            className="mc-hit"
            x={g.left}
            y={g.top}
            width={Math.max(0, g.right - g.left)}
            height={Math.max(0, g.bottom - g.top)}
            tabIndex={0}
            aria-label="Move through the chart with the arrow keys"
            onPointerMove={pick}
            onPointerDown={pick}
            onPointerLeave={(event) => {
              if (event.pointerType === "mouse") onHover(null);
            }}
            onKeyDown={key}
            onBlur={() => onHover(null)}
          />
        </svg>
      )}
      {shown && width > 0 && (
        <Tooltip
          data={data}
          index={shown.index}
          focus={focused?.key ?? null}
          averages={averages}
          type={type}
          currency={currency}
          interval={interval}
          x={g.x(shown.index)}
          width={width}
          price={priceShown}
          priceDigits={scale?.digits ?? 2}
        />
      )}
    </div>
  );
}

function SingleLine({ line, g, uid, zero }: { line: ChartLine; g: Geometry; uid: string; zero: number }) {
  const path = linePath(line.values, g);
  const first = line.values.findIndex((value) => value !== null);
  const area =
    line.last >= 0 && first >= 0
      ? `M${g.x(first).toFixed(1)} ${zero.toFixed(1)}${path.replace(/^M/, "L").replace(/M/g, "L")}L${g.x(line.last).toFixed(1)} ${zero.toFixed(1)}Z`
      : "";
  return (
    <>
      <path className="mc-area" d={area} fill={`url(#${uid}-up)`} clipPath={`url(#${uid}-above)`} />
      <path className="mc-area" d={area} fill={`url(#${uid}-down)`} clipPath={`url(#${uid}-below)`} />
      <g className="mc-line-glow">
        <path className="mc-line mc-line-up" d={path} clipPath={`url(#${uid}-above)`} pathLength={1} />
        <path className="mc-line mc-line-down" d={path} clipPath={`url(#${uid}-below)`} pathLength={1} />
      </g>
      {first === line.last && first >= 0 && (
        <circle
          className="mc-point"
          data-tone={tone(line.values[first] as number)}
          cx={g.x(first)}
          cy={g.y(line.values[first] as number)}
          r={3.5}
        />
      )}
    </>
  );
}

function Tooltip({
  data,
  index,
  focus,
  averages,
  type,
  currency,
  interval,
  x,
  width,
  price,
  priceDigits,
}: {
  data: ChartData;
  index: number;
  focus: string | null;
  averages: Average[];
  type: ChartType;
  currency: string;
  interval: PnlInterval;
  x: number;
  width: number;
  price: PriceLine | null;
  priceDigits: number;
}) {
  const priceValue = price ? price.values[index] : null;
  const priceRow = price ? (
    <div className="mc-tip-price">
      <dt title={`${price.label}, right axis`}>
        <span className="mc-key mc-key-price" aria-hidden="true" />
        <span className="mc-tip-name">{price.label}</span>
      </dt>
      <dd>{priceValue === null ? "—" : priceText(priceValue, Math.max(priceDigits, 1))}</dd>
    </div>
  ) : null;
  const tipWidth = data.lines.length > 1 ? 240 : 212;
  const narrow = width < 520;
  const left = narrow ? 8 : x + 18 + tipWidth > width - 70 ? x - 18 - tipWidth : x + 18;
  const style = { left: Math.max(4, left), width: narrow ? width - 16 - 60 : tipWidth };
  if (data.lines.length > 1) {
    const rows = data.lines
      .map((line) => ({ line, point: line.points[index] }))
      .sort((a, b) => (b.point?.close ?? -Infinity) - (a.point?.close ?? -Infinity));
    return (
      <div className="mc-tip" style={style} role="status">
        <div className="mc-tip-when">{slotLabel(data, index, interval, true)}</div>
        <dl className="mc-tip-rows">
          {rows.map(({ line, point }) => (
            <div key={line.key} data-focus={line.key === focus || undefined}>
              <dt title={line.label}>
                <span className="mc-dot" data-color={line.color} aria-hidden="true" />
                <span className="mc-tip-name">{line.label}</span>
              </dt>
              <dd data-tone={point ? tone(point.close) : undefined}>
                {point ? formatMoney(point.close, currency) : "—"}
              </dd>
            </div>
          ))}
          {priceRow}
        </dl>
        {data.elapsed && <p className="mc-tip-note">Runs lined up from their start</p>}
      </div>
    );
  }
  const bar = data.lines[0]?.points[index];
  if (!bar) return null;
  return (
    <div className="mc-tip" style={style} role="status">
      <div className="mc-tip-when">{slotLabel(data, index, interval, true)}</div>
      <div className="mc-tip-value" data-tone={tone(bar.close)}>
        {formatMoney(bar.close, currency)}
      </div>
      {type === "candles" && (
        <div className="mc-tip-ohlc">
          <span>O {axisMoney(bar.open, currency)}</span>
          <span>H {axisMoney(bar.high, currency)}</span>
          <span>L {axisMoney(bar.low, currency)}</span>
        </div>
      )}
      <dl className="mc-tip-rows">
        <div>
          <dt>Booked</dt>
          <dd data-tone={tone(bar.booked)}>{formatMoney(bar.booked, currency)}</dd>
        </div>
        <div>
          <dt>Open</dt>
          <dd data-tone={tone(bar.open_pnl)}>{formatMoney(bar.open_pnl, currency)}</dd>
        </div>
        <div>
          <dt>Open legs</dt>
          <dd>{bar.open_legs}</dd>
        </div>
        {averages.map((item) => {
          const value = item.values[index];
          return (
            <div key={item.ma.id}>
              <dt>
                <span className="mc-key" data-color={item.ma.color} aria-hidden="true" />
                {item.ma.kind} {item.ma.period}
              </dt>
              <dd>{value === null || value === undefined ? "—" : formatMoney(value, currency)}</dd>
            </div>
          );
        })}
        {priceRow}
      </dl>
      {(bar.stale || bar.filled) && (
        <p className="mc-tip-note">{bar.filled ? "No change recorded in this bar" : "Some prices were missing"}</p>
      )}
    </div>
  );
}
