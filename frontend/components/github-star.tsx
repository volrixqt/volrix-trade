"use client";

import { useEffect, useState } from "react";

import { CloseIcon, StarIcon } from "./icons";

const PROMPT_KEY = "volrix.github-star";

export function queueStarPrompt() {
  try {
    if (!window.localStorage.getItem(PROMPT_KEY)) window.localStorage.setItem(PROMPT_KEY, "pending");
  } catch {}
}

function pending() {
  try {
    return window.localStorage.getItem(PROMPT_KEY) === "pending";
  } catch {
    return false;
  }
}

export function GitHubStarPrompt() {
  const [visible, setVisible] = useState(pending);

  useEffect(() => {
    if (!visible) return;
    try {
      window.localStorage.setItem(PROMPT_KEY, "seen");
    } catch {}
  }, [visible]);

  if (!visible) return null;

  return (
    <aside className="db-github" aria-label="Support Volrix Trade">
      <span>Finding Volrix Trade useful? A GitHub star helps other traders discover it.</span>
      <a
        href="https://github.com/volrixqt/volrix-trade"
        target="_blank"
        rel="noopener noreferrer"
        className="button button-secondary button-sm"
        onClick={() => setVisible(false)}
      >
        <StarIcon />
        Star on GitHub
      </a>
      <button type="button" className="db-link-button" aria-label="Dismiss GitHub invitation" onClick={() => setVisible(false)}>
        <CloseIcon />
      </button>
    </aside>
  );
}
