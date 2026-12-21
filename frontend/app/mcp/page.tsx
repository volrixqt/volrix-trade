import type { Metadata } from "next";

import { AppShell } from "@/components/app-shell";
import { McpPage } from "@/components/mcp";

export const metadata: Metadata = { title: "API & MCP" };

export default function McpRoute() {
  return (
    <AppShell>
      <McpPage />
    </AppShell>
  );
}
