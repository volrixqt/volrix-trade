"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import { usePolling } from "@/lib/use-polling";

import { ConnDialog } from "./conn-dialog";

type Mode = "manual" | "download" | "automatic";
type Status = {
  managed: boolean;
  online: boolean;
  current: string;
  latest?: string;
  ready: boolean;
  mode?: Mode;
  hour?: number;
  phase?: string;
  notes?: string;
  message?: string;
  checked?: number;
  id?: string;
};

const path = "/system/software";

export function SoftwareUpdate({ collapsed }: { collapsed: boolean }) {
  const [state, setState] = useState<Status>();
  const [open, setOpen] = useState(false);
  const [confirm, setConfirm] = useState("");
  const [waiting, setWaiting] = useState("");
  const [error, setError] = useState("");
  const [disconnected, setDisconnected] = useState(false);
  const [first, setFirst] = useState("");
  const active = useRef(false);
  const refresh = useCallback(async () => {
    if (active.current) return;
    active.current = true;
    try {
      const result = await api<Status>(path);
      setFirst((previous) => previous || result.current);
      setState(result);
      setDisconnected(false);
      setWaiting((previous) => previous === result.id ? previous : "");
    } catch {
      setDisconnected(true);
    } finally {
      active.current = false;
    }
  }, []);
  useEffect(() => {
    const timer = window.setTimeout(refresh, 0);
    return () => window.clearTimeout(timer);
  }, [refresh]);
  usePolling(refresh, state?.managed === false ? null : open || waiting ? 3000 : 60000);

  if (!state) return null;
  if (!state.managed) {
    return (
      <a className="side-link" aria-label="Software releases" title="Source install · View releases"
        href="https://github.com/volrixqt/volrix-trade/releases" target="_blank" rel="noopener noreferrer">
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
          strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 16V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4" />
        </svg>
        {!collapsed && <span className="side-link-label">Software releases</span>}
      </a>
    );
  }
  const busy = ["checking", "downloading", "verifying", "switching", "recovering"].includes(state.phase ?? "");
  const disabled = !!waiting || !state.online || busy || disconnected;
  const changed = first !== state.current;
  const label = changed ? "Reload workspace" : state.latest ? "Update available" : "Software updates";
  const hour = state.hour ?? 3;
  const mode = state.mode ?? "download";

  async function submit(action: string, settings = {}) {
    setError("");
    setConfirm("");
    setWaiting(state?.id ?? "");
    try {
      await api(path, { body: { action, version: state?.latest ?? "", ...settings } });
      window.setTimeout(() => setWaiting(""), 10000);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Try again shortly.");
      setWaiting("");
    }
  }

  return (
    <>
      <button type="button" className="side-link software-link" aria-label={label} title={label}
        data-available={!!state.latest || changed} onClick={() => { setOpen(true); void refresh(); }}>
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
          strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 16V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4" />
        </svg>
        {!collapsed && <span className="side-link-label">{label}</span>}
      </button>
      {open && (
        <ConnDialog label="Software updates" onClose={() => { setOpen(false); setConfirm(""); }}>
          <div className="software-panel">
            <h2>Software updates</h2>
            <div className="software-version">
              <strong>Volrix Trade {state.current}</strong>
              {state.latest && <span>→ {state.latest}</span>}
            </div>
            {state.latest && state.notes && <div className="software-notes">{state.notes}</div>}
            <p role="status">
              {disconnected ? "Waiting for the workspace to reconnect…" :
                !state.online ? "Open the Volrix Trade installer on the host to resume update checks." :
                waiting ? "Sending request…" : state.message || (state.ready ? "Downloaded and ready for review." :
                  state.latest ? "A new release is available." : "Ready to check for releases.")}
            </p>
            {changed ? (
              <button className="button button-primary" onClick={() => window.location.reload()}>Reload workspace</button>
            ) : (
              <>
                {state.checked && <small>Last checked {new Date(state.checked * 1000).toLocaleString()}</small>}
                <label>Update preference
                  <select value={mode} disabled={disabled}
                    onChange={(e) => void submit("settings", { mode: e.target.value, hour })}>
                    <option value="manual">Only when I check</option>
                    <option value="download">Download automatically, ask before installing</option>
                    <option value="automatic">Install automatically on paper-only workspaces</option>
                  </select>
                </label>
                {mode === "automatic" && (
                  <label>Daily maintenance window (UTC)
                    <select value={hour} disabled={disabled}
                      onChange={(e) => void submit("settings", { mode, hour: Number(e.target.value) })}>
                      {Array.from({ length: 24 }, (_, h) => (
                        <option key={h} value={h}>{String(h).padStart(2, "0")}:00 – {String(h).padStart(2, "0")}:15</option>
                      ))}
                    </select>
                    <small>Starts only when idle. Any connected broker requires manual approval.</small>
                  </label>
                )}
                {confirm && confirm === state.latest && (
                  <p className="software-warning">This restarts the workspace. Verify all accounts are flat, stop scheduled runs and avoid new orders. The updater checks broker activity and keeps the previous data volumes for recovery.</p>
                )}
                {error && <p role="alert">{error}</p>}
                <div className="button-row">
                  <button className="button button-secondary" disabled={disabled} onClick={() => void submit("check")}>Check now</button>
                  {state.latest && (!state.ready ? (
                    <button className="button button-primary" disabled={disabled} onClick={() => void submit("download")}>Download</button>
                  ) : confirm === state.latest ? (
                    <button className="button button-primary" disabled={disabled} onClick={() => void submit("install")}>Confirm restart</button>
                  ) : (
                    <button className="button button-primary" disabled={disabled} onClick={() => setConfirm(state.latest ?? "")}>Update now</button>
                  ))}
                </div>
              </>
            )}
          </div>
        </ConnDialog>
      )}
    </>
  );
}
