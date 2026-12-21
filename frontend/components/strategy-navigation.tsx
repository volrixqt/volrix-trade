import Link from "next/link";

const SECTIONS = [
  { href: "/strategies", label: "Strategies" },
  { href: "/performance", label: "Performance" },
  { href: "/positions", label: "Broker positions", short: "Positions" },
  { href: "/orders", label: "Orders" },
] as const;

type Section = { href: string; label: string; short?: string };

export function StrategyNavigation({ current }: { current: (typeof SECTIONS)[number]["href"] }) {
  return (
    <nav className="section-tabs" aria-label="Strategies">
      {SECTIONS.map(({ href, label, short }: Section) => (
        <Link key={href} href={href} className="section-tab" aria-current={href === current ? "page" : undefined}>
          {short ? (
            <>
              <span className="section-tab-full">{label}</span>
              <span className="section-tab-short">{short}</span>
            </>
          ) : (
            label
          )}
        </Link>
      ))}
    </nav>
  );
}
