"use client";

import { useEffect, useRef, useState } from "react";

import { Floating } from "./floating";
import { CheckIcon, MonitorIcon, MoonIcon, SunIcon } from "./icons";

export const THEME_KEY = "volrix.theme";

export const THEME_SCRIPT = `try{var t=localStorage.getItem("${THEME_KEY}");var d=t==="dark"||(t!=="light"&&matchMedia("(prefers-color-scheme: dark)").matches);document.documentElement.dataset.theme=d?"dark":"light"}catch(e){}`;

export type ThemeChoice = "light" | "dark" | "system";

const THEME_EVENT = "volrix-theme";

export const THEME_CHOICES: { value: ThemeChoice; label: string; icon: typeof SunIcon }[] = [
  { value: "light", label: "Light", icon: SunIcon },
  { value: "dark", label: "Dark", icon: MoonIcon },
  { value: "system", label: "System", icon: MonitorIcon },
];

function stored(): ThemeChoice {
  const value = window.localStorage.getItem(THEME_KEY);
  return value === "light" || value === "dark" ? value : "system";
}

function apply(choice: ThemeChoice) {
  const dark = choice === "dark" || (choice === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
}

export function useTheme() {
  const [choice, setChoice] = useState<ThemeChoice | null>(null);
  const [dark, setDark] = useState(false);

  useEffect(() => {
    const read = () => {
      setChoice(stored());
      setDark(document.documentElement.dataset.theme === "dark");
    };
    const timer = window.setTimeout(read, 0);
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const follow = () => {
      if (stored() !== "system") return;
      apply("system");
      setDark(media.matches);
    };
    media.addEventListener("change", follow);
    window.addEventListener(THEME_EVENT, read);
    return () => {
      window.clearTimeout(timer);
      media.removeEventListener("change", follow);
      window.removeEventListener(THEME_EVENT, read);
    };
  }, []);

  function pick(next: ThemeChoice) {
    if (next === "system") window.localStorage.removeItem(THEME_KEY);
    else window.localStorage.setItem(THEME_KEY, next);
    apply(next);
    window.dispatchEvent(new Event(THEME_EVENT));
  }

  return { choice, dark, pick };
}

export function ThemeMenu() {
  const { choice, dark, pick } = useTheme();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function away(event: MouseEvent) {
      const target = event.target as Node;
      if (!box.current?.contains(target) && !menu.current?.contains(target)) setOpen(false);
    }
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  return (
    <div className="theme-menu" ref={box}>
      <button
        type="button"
        className="side-icon-button"
        ref={button}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="Appearance"
        title="Appearance"
        onClick={() => setOpen(!open)}
      >
        {dark ? <MoonIcon /> : <SunIcon />}
      </button>
      {open && (
        <Floating anchor={button} panel={menu} placement="above-start">
          {(style) => (
            <div className="side-menu theme-options" role="menu" aria-label="Appearance" ref={menu} style={style}>
              {THEME_CHOICES.map(({ value, label, icon: Glyph }) => (
                <button
                  key={value}
                  type="button"
                  role="menuitemradio"
                  aria-checked={choice === value}
                  className="side-menu-item"
                  onClick={() => {
                    pick(value);
                    setOpen(false);
                  }}
                >
                  <Glyph />
                  {label}
                  {choice === value && <CheckIcon className="side-menu-check" />}
                </button>
              ))}
            </div>
          )}
        </Floating>
      )}
    </div>
  );
}
