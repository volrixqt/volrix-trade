"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type MouseEvent,
  type ReactNode,
} from "react";

import { ConnDialog } from "./conn-dialog";
import { StrategyDetailView } from "./strategy-detail";

type Popup = { id: number; tab: string | null; key: number };

const StrategyPopupContext = createContext<((id: number, tab?: string | null) => void) | null>(null);

export function StrategyPopupProvider({ children }: { children: ReactNode }) {
  const [popup, setPopup] = useState<Popup | null>(null);
  const [shownOn, setShownOn] = useState<string | null>(null);
  const pathname = usePathname();
  const open = useCallback(
    (id: number, tab: string | null = null) => {
      setShownOn(pathname);
      setPopup((current) => ({ id, tab, key: (current?.key ?? 0) + 1 }));
    },
    [pathname],
  );

  useEffect(() => {
    if (popup && shownOn !== null && pathname !== shownOn) {
      const timer = window.setTimeout(() => setPopup(null), 0);
      return () => window.clearTimeout(timer);
    }
  }, [pathname, popup, shownOn]);

  return (
    <StrategyPopupContext.Provider value={open}>
      {children}
      {popup && (
        <ConnDialog key={popup.key} label="Strategy" size="xl" onClose={() => setPopup(null)}>
          <div className="strategy-area strat-popup">
            <StrategyDetailView strategyId={popup.id} initialTab={popup.tab} popup />
          </div>
        </ConnDialog>
      )}
    </StrategyPopupContext.Provider>
  );
}

function plainClick(event: MouseEvent<HTMLAnchorElement>): boolean {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
}

export function StrategyLink({
  strategyId,
  tab,
  className,
  title,
  children,
}: {
  strategyId: number;
  tab?: string;
  className?: string;
  title?: string;
  children: ReactNode;
}) {
  const open = useContext(StrategyPopupContext);
  const href = `/strategies/${strategyId}${tab ? `?tab=${tab}` : ""}`;
  return (
    <Link
      href={href}
      className={className}
      title={title}
      onClick={(event) => {
        if (!open || !plainClick(event)) return;
        event.preventDefault();
        open(strategyId, tab ?? null);
      }}
    >
      {children}
    </Link>
  );
}
