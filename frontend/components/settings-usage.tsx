"use client";

import { useState } from "react";

import { api, toApiError, type TelemetrySettings } from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { FormAlert } from "./form-alert";
import { Button, Card, Notice, Skeleton, Switch } from "./ui";

export const USAGE_DOCS_URL = "https://github.com/volrixqt/volrix-trade/blob/main/docs/telemetry.md";

const USAGE_SUMMARY =
  "Usage statistics are off by default. If you turn them on, Volrix receives hourly counts by broker, response times and errors with a random installation ID. Reports exclude credentials, strategy code and order details.";

function pretty(body: string): string {
  try {
    return JSON.stringify(JSON.parse(body), null, 2);
  } catch {
    return body;
  }
}

function when(value: string | null): string {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

export function useUsageSwitch() {
  const settings = useApi<TelemetrySettings>("/settings/telemetry");
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  async function set(enabled: boolean, path = "/settings/telemetry") {
    setSaving(true);
    setFailure(null);
    try {
      settings.setData(await api<TelemetrySettings>(path, { method: "PUT", body: { enabled } }));
    } catch (error) {
      setFailure(toApiError(error, "Couldn't save this setting. Try again.").message);
    } finally {
      setSaving(false);
    }
  }

  return { settings, saving, failure, set };
}

export function UsageCard() {
  const { settings, saving, failure, set } = useUsageSwitch();
  const [resetting, setResetting] = useState(false);
  const [resetFailure, setResetFailure] = useState<string | null>(null);
  const data = settings.data;

  async function resetId() {
    setResetting(true);
    setResetFailure(null);
    try {
      settings.setData(await api<TelemetrySettings>("/settings/telemetry/reset-id", { method: "POST" }));
    } catch (error) {
      setResetFailure(toApiError(error, "Couldn't reset the ID. Try again.").message);
    } finally {
      setResetting(false);
    }
  }

  return (
    <Card
      title="Usage statistics"
      description={
        <>
          {USAGE_SUMMARY}{" "}
          <a href={USAGE_DOCS_URL} target="_blank" rel="noreferrer">
            Learn more
          </a>
        </>
      }
    >
      {settings.error && <Notice tone="danger">{settings.error.message}</Notice>}
      {!data && !settings.error && <Skeleton lines={4} />}
      {data && (
        <div className="form usage-stats">
          {failure && <FormAlert>{failure}</FormAlert>}
          <Switch
            id="usage-enabled"
            checked={data.enabled}
            disabled={saving}
            onChange={(enabled) => set(enabled)}
            label="Send anonymous usage statistics"
            description="Turning it off stops sending at once and clears the counts and any unsent reports."
          />
          <div className="settings-rows">
            <div className="settings-row">
              <div className="settings-row-text">
                <span className="settings-row-label">Random ID</span>
                <span className="field-hint">
                  Groups this app&apos;s hourly reports. It isn&apos;t linked to you or your accounts.
                </span>
              </div>
              <div className="usage-id">
                <span className="settings-row-value mono">{data.instance_id ?? "Not made yet"}</span>
                <Button
                  id="usage-reset-id"
                  size="sm"
                  onClick={resetId}
                  busy={resetting}
                  busyLabel="Resetting…"
                  disabled={!data.instance_id}
                >
                  Reset ID
                </Button>
              </div>
            </div>
            <div className="settings-row">
              <div className="settings-row-text">
                <span className="settings-row-label">Sent to</span>
                <span className="field-hint">The receiving server can see your IP address.</span>
              </div>
              <span className="settings-row-value mono">{data.endpoint}</span>
            </div>
          </div>
          {resetFailure && <FormAlert>{resetFailure}</FormAlert>}
          {data.enabled && data.problem && <Notice tone="warning">{data.problem}</Notice>}
          <details id="usage-report" className="usage-report">
            <summary>See what&apos;s sent</summary>
            {data.report ? (
              <>
                <p className="field-hint">
                  {data.report.kind === "sent"
                    ? `The last report, sent ${when(data.report.at)}, exactly as sent (spaced out for reading).`
                    : "Nothing has been sent yet. This report is waiting to go, spaced out for reading."}
                  {data.pending > 0 && data.report.kind === "sent" && ` ${data.pending} waiting to send.`}
                </p>
                <pre>{pretty(data.report.body)}</pre>
              </>
            ) : (
              <p className="field-hint">
                {data.enabled
                  ? "Nothing sent yet. The first report goes a few minutes after the first full hour ends."
                  : "No reports are sent while usage statistics are off."}
              </p>
            )}
          </details>
          <Switch
            id="install-count"
            checked={data.install_count.enabled}
            disabled={saving}
            onChange={(enabled) => set(enabled, "/settings/telemetry/install")}
            label="Count this install"
            description="Sends this install's random ID and the app version once a day."
          />
        </div>
      )}
    </Card>
  );
}
