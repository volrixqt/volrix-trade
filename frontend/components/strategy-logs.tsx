"use client";

import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { strategiesApi, toApiError, type StrategyLogLevel, type StrategyLogLine } from "@/lib/api";
import { formatClock, formatClockFull } from "@/lib/format";
import { usePolling } from "@/lib/use-polling";

import { Button, Notice } from "./ui";

const POLL_MS = 2_000;
const FIRST_LIMIT = 300;
const MAX_LINES = 3_000;

const LEVELS: { value: StrategyLogLevel; label: string }[] = [
  { value: "print", label: "Print" },
  { value: "info", label: "Info" },
  { value: "warning", label: "Warning" },
  { value: "error", label: "Error" },
];

export function StrategyLogs({ strategyId, active }: { strategyId: number; active: boolean }) {
  const [lines, setLines] = useState<StrategyLogLine[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [following, setFollowing] = useState(true);
  const [unseen, setUnseen] = useState(0);
  const [hidden, setHidden] = useState<StrategyLogLevel[]>([]);
  const box = useRef<HTMLDivElement>(null);
  const loading = useRef(false);
  const followingRef = useRef(true);
  const lastId = useRef<number | null>(null);
  const loadedRef = useRef(false);

  const fetchLines = useCallback(async () => {
    if (loading.current) return;
    loading.current = true;
    try {
      const first = !loadedRef.current;
      const result = await strategiesApi.logs(strategyId, first ? { limit: FIRST_LIMIT } : { after_id: lastId.current });
      setFailure(null);
      loadedRef.current = true;
      setLoaded(true);
      if (result.lines.length > 0) {
        setLines((current) => {
          const known = new Set(current.map((line) => line.id));
          const merged = [...current, ...result.lines.filter((line) => !known.has(line.id))];
          return merged.length > MAX_LINES ? merged.slice(merged.length - MAX_LINES) : merged;
        });
        if (!followingRef.current && !first) setUnseen((count) => count + result.lines.length);
      }
      if (result.last_id !== null && result.last_id !== undefined) lastId.current = result.last_id;
      else if (result.lines.length > 0) lastId.current = result.lines[result.lines.length - 1].id;
    } catch (error) {
      setFailure(toApiError(error, "Couldn't read the logs.").message);
    } finally {
      loading.current = false;
    }
  }, [strategyId]);

  useEffect(() => {
    if (!active) return;
    const timer = setTimeout(() => void fetchLines(), 0);
    return () => clearTimeout(timer);
  }, [active, fetchLines]);

  usePolling(() => void fetchLines(), active ? POLL_MS : null);

  useLayoutEffect(() => {
    const element = box.current;
    if (element && followingRef.current) element.scrollTop = element.scrollHeight;
  }, [lines, hidden, active]);

  function onScroll() {
    const element = box.current;
    if (!element) return;
    const atBottom = element.scrollHeight - element.scrollTop - element.clientHeight < 24;
    if (atBottom !== followingRef.current) {
      followingRef.current = atBottom;
      setFollowing(atBottom);
      if (atBottom) setUnseen(0);
    }
  }

  function jumpToLatest() {
    followingRef.current = true;
    setFollowing(true);
    setUnseen(0);
    const element = box.current;
    if (element) element.scrollTop = element.scrollHeight;
  }

  const shown = lines.filter((line) => !hidden.includes(line.level));

  return (
    <section className="strategy-logs" aria-label="Logs">
      <div className="logs-toolbar">
        <div className="filter-chips" role="group" aria-label="Levels shown">
          {LEVELS.map((level) => (
            <button
              key={level.value}
              type="button"
              className="filter-chip"
              aria-pressed={!hidden.includes(level.value)}
              onClick={() =>
                setHidden((current) =>
                  current.includes(level.value) ? current.filter((item) => item !== level.value) : [...current, level.value],
                )
              }
            >
              {level.label}
            </button>
          ))}
        </div>
        <span className="field-hint" aria-live="polite">
          {following ? "Following: new lines every 2 seconds" : "Paused while you scroll up"}
        </span>
        {!following && (
          <Button size="sm" onClick={jumpToLatest}>
            {unseen > 0 ? `${unseen} new · Jump to latest` : "Jump to latest"}
          </Button>
        )}
      </div>
      {failure && <Notice tone="warning">{failure}</Notice>}
      <div className="log-box" ref={box} onScroll={onScroll} tabIndex={0} role="log" aria-label="Strategy log" aria-live="off">
        {!loaded && !failure && <p className="muted">Loading the log…</p>}
        {loaded && shown.length === 0 && (
          <p className="muted">
            {lines.length === 0
              ? "Nothing logged yet. The strategy's print() output, self.log(...) and the runner's messages appear here."
              : "No line at the chosen levels."}
          </p>
        )}
        {shown.map((line, index) => {
          const previous = shown[index - 1];
          const newRun = line.run_id && previous && previous.run_id !== line.run_id;
          return (
            <Fragment key={line.id}>
              {newRun && <div className="log-run">Run {line.run_id}</div>}
              <div className={`log-line log-${line.level}`}>
                <span className="log-time" title={formatClockFull(line.at)}>
                  {formatClock(line.at)}
                </span>
                <span className="log-level">{line.level}</span>
                <span className="log-text">{line.text}</span>
              </div>
            </Fragment>
          );
        })}
      </div>
      {lines.length >= MAX_LINES && <p className="field-hint">Showing the latest {MAX_LINES.toLocaleString("en-IN")} lines.</p>}
    </section>
  );
}
