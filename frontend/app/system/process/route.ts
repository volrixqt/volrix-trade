import { backendUrl } from "@/lib/backend";

const SETTLE_MS = 300;
const STALE_MS = 120_000;

let last: { at: number; cpu: number } | null = null;

function cpuMs(): number {
  const usage = process.cpuUsage();
  return (usage.user + usage.system) / 1000;
}

async function cpuPercent(): Promise<number> {
  if (!last || performance.now() - last.at > STALE_MS) {
    last = { at: performance.now(), cpu: cpuMs() };
    await new Promise((resolve) => setTimeout(resolve, SETTLE_MS));
  }
  const now = { at: performance.now(), cpu: cpuMs() };
  const elapsed = now.at - last.at;
  const percent = elapsed > 0 ? ((now.cpu - last.cpu) / elapsed) * 100 : 0;
  if (elapsed >= 200) last = now;
  return Math.max(0, Math.round(percent * 10) / 10);
}

async function signedIn(cookie: string): Promise<boolean> {
  try {
    const response = await fetch(backendUrl("/api/auth/me"), {
      headers: { cookie },
      cache: "no-store",
      signal: AbortSignal.timeout(3000),
    });
    return response.ok;
  } catch {
    return false;
  }
}

export async function GET(request: Request) {
  if (!(await signedIn(request.headers.get("cookie") ?? ""))) {
    return Response.json({ detail: "Sign in to see this." }, { status: 401 });
  }
  const uptime = process.uptime();
  return Response.json(
    {
      pid: process.pid,
      started_at: new Date(Date.now() - uptime * 1000).toISOString(),
      uptime_s: Math.round(uptime),
      rss_bytes: process.memoryUsage.rss(),
      cpu_percent: await cpuPercent(),
      node: process.version,
      mode: process.env.NODE_ENV ?? "production",
    },
    { headers: { "cache-control": "no-store" } },
  );
}
