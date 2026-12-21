import type { Metadata } from "next";
import { DM_Sans } from "next/font/google";
import type { ReactNode } from "react";

import { THEME_SCRIPT } from "@/components/theme-toggle";

import "./globals.css";
import "./styles/strategies.css";
import "./styles/strategy-bulk.css";
import "./styles/connections.css";
import "./styles/general.css";
import "./styles/dashboard.css";
import "./styles/system.css";
import "./styles/ticker.css";
import "./styles/pnl.css";
import "./styles/reconcile.css";
import "./styles/performance.css";
import "./styles/strategy-calendar-run.css";
import "./styles/kill-switch.css";
import "./styles/domain.css";

const dmSans = DM_Sans({ subsets: ["latin"], variable: "--font-dm-sans", display: "swap" });

export const metadata: Metadata = {
  title: { default: "Volrix Trade", template: "%s · Volrix Trade" },
  description: "Self-hosted algorithmic trading workspace",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className={dmSans.variable} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
