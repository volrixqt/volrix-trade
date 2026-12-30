import Image from "next/image";

// Broker names and logos belong to their owners and aren't covered by this project's license.
const LOGOS: Record<string, { src: string; fill?: boolean }> = {
  kite: { src: "/logos/kite.svg" },
  fivepaisa: { src: "/logos/5paisa.png", fill: true },
  fyers: { src: "/logos/fyers.svg" },
  angelone: { src: "/logos/angelone.svg" },
  pocketful: { src: "/logos/pocketful.svg", fill: true },
  upstox: { src: "/logos/upstox.png", fill: true },
  arrow: { src: "/logos/arrow.svg" },
  delta: { src: "/logos/delta.svg" },
  nubra: { src: "/logos/nubra.png" },
  kotak: { src: "/logos/kotak.svg" },
  paper: { src: "/logos/paper.svg" },
};

export function BrokerMark({ broker, size = "md" }: { broker: string; size?: "sm" | "md" | "lg" }) {
  const logo = LOGOS[broker];
  const pixels = size === "lg" ? 42 : size === "sm" ? 24 : 36;
  return (
    <span className={`broker-mark broker-mark-${size}${logo?.fill ? " broker-mark-fill" : ""}`} aria-hidden="true">
      {logo ? (
        <Image src={logo.src} alt="" width={pixels} height={pixels} unoptimized />
      ) : (
        <span className="broker-initials">{broker.slice(0, 2).toUpperCase()}</span>
      )}
    </span>
  );
}
