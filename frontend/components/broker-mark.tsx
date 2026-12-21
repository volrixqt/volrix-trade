import Image from "next/image";

const initials: Record<string, string> = {
  fivepaisa: "5P",
  angelone: "AO",
  pocketful: "PF",
};

export function BrokerMark({ broker, size = "md" }: { broker: string; size?: "sm" | "md" | "lg" }) {
  const pixels = size === "lg" ? 42 : size === "sm" ? 24 : 36;
  return (
    <span className={`broker-mark broker-mark-${size}`} aria-hidden="true">
      {broker === "paper" ? (
        <Image src="/logos/paper.svg" alt="" width={pixels} height={pixels} unoptimized />
      ) : (
        <span className="broker-initials">{initials[broker] ?? broker.slice(0, 2).toUpperCase()}</span>
      )}
    </span>
  );
}
