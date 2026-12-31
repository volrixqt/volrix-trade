"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import { usePolling } from "@/lib/use-polling";

import { ConnDialog } from "./conn-dialog";
import { CopyBlock } from "./copy-field";

type Mode = "manual" | "download";
type Status = {
  managed: boolean;
  source?: boolean;
  online: boolean;
  current: string;
  latest?: string;
  ready: boolean;
  mode?: Mode;
  phase?: string;
  notes?: string;
  message?: string;
  checked?: number;
  id?: string;
  command?: string;
};

const path = "/system/software";
const repository = "https://github.com/volrixqt/volrix-trade";

export function SoftwareUpdate({ collapsed }: { collapsed: boolean }) {
  const [state, setState] = useState<Status>();
  const [open, setOpen] = useState(false);
  const [confirm, setConfirm] = useState("");
  const [warnings, setWarnings] = useState<string[]>([]);
  const [checking, setChecking] = useState(false);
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
  usePolling(refresh, open || waiting ? 3000 : 60000);

  if (!state) return null;
  const busy = ["checking", "downloading", "verifying", "switching", "recovering"].includes(state.phase ?? "");
  const disabled = !!waiting || checking || !state.online || busy || disconnected;
  const changed = first !== state.current;
  const label = changed ? "Reload workspace" : state.latest ? `${state.latest} available` : "Software updates";
  const mode: Mode = state.mode === "manual" ? "manual" : "download";

  async function submit(action: string, settings = {}) {
    setError("");
    setConfirm("");
    setWaiting(state?.id ?? "");
    try {
      await api(path, { body: { action, version: state?.latest ?? "", ...settings } });
      window.setTimeout(() => setWaiting(""), 10000);
      void refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Try again shortly.");
      setWaiting("");
    }
  }

  async function review() {
    setError("");
    setChecking(true);
    try {
      const result = await api<{ warnings: string[] }>(`${path}/warnings`);
      setWarnings(result.warnings);
      setConfirm(state?.latest ?? "");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Try again shortly.");
    } finally {
      setChecking(false);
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
                waiting ? "Sending request…" : checking ? "Checking accounts, strategies and orders…" : state.message || (state.ready ? "Downloaded and ready for review." :
                  state.latest ? "A new release is available." : "Ready to check for releases.")}
            </p>
            {changed ? (
              <button className="button button-primary" onClick={() => window.location.reload()}>Reload workspace</button>
            ) : !state.managed ? (
              <>
                {state.checked && <small>Last checked {new Date(state.checked * 1000).toLocaleString()}</small>}
                {state.command && (
                  <>
                    <p>To update, run this on the machine that runs Volrix Trade, in the folder you installed it from:</p>
                    <CopyBlock value={state.command} label="Update command" />
                    <p className="software-warning">This restarts Volrix Trade. First stop your strategies, check for open orders and positions, and back up your data and keys.</p>
                  </>
                )}
                <small>
                  Want to update from here?{" "}
                  <a className="link-button" target="_blank" rel="noopener noreferrer"
                    href={`${repository}/blob/main/docs/security.md#one-click-updates-for-a-source-install`}>Turn on one-click updates</a>
                </small>
                {error && <p role="alert">{error}</p>}
                <div className="button-row">
                  <button className="button button-secondary" disabled={disabled} onClick={() => void submit("check")}>Check now</button>
                  <a className="button button-ghost" target="_blank" rel="noopener noreferrer"
                    href={state.latest ? `${repository}/releases/tag/${state.latest}` : `${repository}/releases`}>Release notes</a>
                  {state.latest && (
                    <a className="button button-ghost" target="_blank" rel="noopener noreferrer"
                      href={`${repository}/blob/main/docs/security.md#upgrading-an-existing-install`}>Upgrade guide</a>
                  )}
                </div>
              </>
            ) : (
              <>
                {state.checked && <small>Last checked {new Date(state.checked * 1000).toLocaleString()}</small>}
                {!state.source && (
                  <label>Update preference
                    <select value={mode} disabled={disabled}
                      onChange={(e) => void submit("settings", { mode: e.target.value })}>
                      <option value="manual">Only when I check</option>
                      <option value="download">Download automatically, ask before installing</option>
                    </select>
                  </label>
                )}
                {confirm && confirm === state.latest && (
                  <div className="software-warning">
                    {warnings.length > 0 && (
                      <ul>{warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>
                    )}
                    <p>
                      Volrix goes offline for about a minute, longer if it has a lot of data to back up.
                      {warnings.length > 0 && " Until it is back, it doesn’t watch stop-losses or exits. If the new version can’t start, your earlier data is restored, so check your broker for orders placed in between."}
                    </p>
                  </div>
                )}
                {error && <p role="alert">{error}</p>}
                <div className="button-row">
                  <button className="button button-secondary" disabled={disabled} onClick={() => void submit("check")}>Check now</button>
                  {state.latest && (!state.ready ? (
                    <button className="button button-primary" disabled={disabled} onClick={() => void submit("download")}>Download</button>
                  ) : confirm === state.latest ? (
                    <button className="button button-primary" disabled={disabled} onClick={() => void submit("install", { accepted: warnings })}>{warnings.length > 0 ? "Update anyway" : "Confirm restart"}</button>
                  ) : (
                    <button className="button button-primary" disabled={disabled} onClick={() => void review()}>Update now</button>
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
