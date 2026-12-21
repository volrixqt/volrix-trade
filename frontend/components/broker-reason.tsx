import { plainReason } from "@/lib/broker-reason";

export function BrokerReason({ text, lead }: { text: string; lead?: string }) {
  const plain = plainReason(text);
  return (
    <span className="broker-reason">
      <span className="broker-reason-plain">
        {lead}
        {plain ?? text}
      </span>
      {plain && <span className="broker-reason-raw">{text}</span>}
    </span>
  );
}
