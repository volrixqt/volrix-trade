"use client";

import { useLayoutEffect, useState, type CSSProperties, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";

export type Placement = "below-end" | "below-start" | "above-start" | "above-end";

const GAP = 6;
const EDGE = 8;
const HIDDEN: CSSProperties = { position: "fixed", top: 0, left: 0, visibility: "hidden" };

function place(anchor: DOMRect, width: number, height: number, placement: Placement): CSSProperties {
  const wantsAbove = placement.startsWith("above");
  const roomAbove = anchor.top - GAP - EDGE;
  const roomBelow = window.innerHeight - anchor.bottom - GAP - EDGE;
  const above = wantsAbove
    ? roomAbove >= height || roomAbove >= roomBelow
    : roomBelow < height && roomAbove > roomBelow;
  const start = placement.endsWith("start") ? anchor.left : anchor.right - width;
  const left = Math.max(EDGE, Math.min(start, window.innerWidth - width - EDGE));
  const top = above
    ? Math.max(EDGE, anchor.top - GAP - height)
    : Math.min(anchor.bottom + GAP, window.innerHeight - height - EDGE);
  return { position: "fixed", top, left, right: "auto", bottom: "auto", margin: 0 };
}

export function Floating({
  anchor,
  panel,
  placement,
  children,
}: {
  anchor: RefObject<HTMLElement | null>;
  panel: RefObject<HTMLElement | null>;
  placement: Placement;
  children: (style: CSSProperties) => ReactNode;
}) {
  const [style, setStyle] = useState<CSSProperties>(HIDDEN);
  const [host, setHost] = useState<Element | null>(null);

  useLayoutEffect(() => {
    function locate() {
      setHost(anchor.current?.closest("dialog[open]") ?? document.body);
    }
    locate();
  }, [anchor]);

  useLayoutEffect(() => {
    function measure() {
      const box = anchor.current?.getBoundingClientRect();
      const node = panel.current;
      if (!box || !node) return;
      setStyle(place(box, node.offsetWidth, node.offsetHeight, placement));
    }
    measure();
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", measure, true);
    return () => {
      window.removeEventListener("resize", measure);
      window.removeEventListener("scroll", measure, true);
    };
  }, [anchor, panel, placement, host]);

  return host ? createPortal(children(style), host) : null;
}
