import { formatInr } from "./format";

const NUMBER = "(-?[\\d,]+(?:\\.\\d+)?)";

function money(text: string): number {
  return Number(text.replace(/,/g, ""));
}

function margin(short: number | null, available: number | null): string {
  if (short === null) return "Not enough margin for this order.";
  const gap = Math.abs(short);
  if (available === null) return `Not enough margin: ${formatInr(gap)} short.`;
  return `Not enough margin: needs ${formatInr(available + gap)}, has ${formatInr(available)}, ${formatInr(gap)} short.`;
}

function cause(raw: string): string | null {
  let found = new RegExp(`Margin Shortfall:\\s*INR\\s*${NUMBER}\\s*Available:\\s*INR\\s*${NUMBER}`, "i").exec(raw);
  if (found) return margin(money(found[1]), money(found[2]));
  found = new RegExp(`Cash Available:\\s*${NUMBER}\\s*,\\s*Additional margin required:\\s*${NUMBER}`, "i").exec(raw);
  if (found) return margin(money(found[2]), money(found[1]));
  found = new RegExp(`Margin shortfall\\s*:\\s*(?:Rs\\.?|INR|₹)?\\s*${NUMBER}`, "i").exec(raw);
  if (found) return margin(money(found[1]), null);
  if (/insufficient[_ ]margin|not enough margin|margin exceeds|margin shortfall/i.test(raw)) return margin(null, null);
  if (/couldn't connect through static ip/i.test(raw)) return "Couldn't reach the broker through the account's static IP.";
  found = /(\d{1,3}(?:\.\d{1,3}){3}) is not a registered IP/i.exec(raw);
  if (found) return `The broker doesn't accept orders from ${found[1]}. Register this IP with the broker.`;
  if (/static ip|registered ip|no ips configured|allowed ips|ip not whitelisted|not whitelisted/i.test(raw)) {
    return "The broker doesn't accept orders from this server's IP. Register it as a static IP with the broker.";
  }
  if (/add funds|insufficient (?:funds|balance)|not enough (?:funds|balance)/i.test(raw)) {
    return "Not enough funds in the account.";
  }
  if (/no last price/i.test(raw)) return "No last price for this instrument, so the market order couldn't be priced.";
  return null;
}

export function plainReason(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const text = cause(raw);
  if (text === null) return null;
  const done = /Executed\s+([\d.]+)\s+of\s+([\d.]+)\s+(\w+)/i.exec(raw);
  if (done && Number(done[1]) > 0) return `Filled ${done[1]} of ${done[2]} ${done[3]}. ${text}`;
  return text;
}

export function reasonLines(raw: string | null | undefined): string {
  const plain = plainReason(raw);
  return plain ? `${plain}\n${raw}` : (raw ?? "");
}
