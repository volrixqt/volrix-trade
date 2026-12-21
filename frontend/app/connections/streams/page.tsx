import type { Metadata } from "next";

import { StreamsPage } from "@/components/streams";

export const instant = false;

export const metadata: Metadata = { title: "Data streaming" };

export default function StreamsRoute() {
  return (
    <div className="connections connections-streams">
      <StreamsPage />
    </div>
  );
}
