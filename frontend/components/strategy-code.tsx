"use client";

import { useEffect, useRef, useState, type KeyboardEvent } from "react";

const INDENT = "    ";

function lineAt(text: string, offset: number): number {
  let line = 1;
  for (let index = 0; index < offset && index < text.length; index += 1) if (text.charCodeAt(index) === 10) line += 1;
  return line;
}

function lineStartOffset(text: string, line: number): number {
  let offset = 0;
  for (let current = 1; current < line; current += 1) {
    const next = text.indexOf("\n", offset);
    if (next === -1) return text.length;
    offset = next + 1;
  }
  return offset;
}

function replaceRange(element: HTMLTextAreaElement, start: number, end: number, text: string, onChange: (value: string) => void) {
  element.focus();
  element.setSelectionRange(start, end);
  const inserted = typeof document.execCommand === "function" && document.execCommand("insertText", false, text);
  if (!inserted) {
    const value = element.value.slice(0, start) + text + element.value.slice(end);
    onChange(value);
  }
}

export function CodeEditor({
  id,
  value,
  onChange,
  readOnly,
  invalid,
  describedBy,
  jump,
}: {
  id: string;
  value: string;
  onChange: (value: string) => void;
  readOnly?: boolean;
  invalid?: boolean;
  describedBy?: string;
  jump?: { line: number; seq: number } | null;
}) {
  const area = useRef<HTMLTextAreaElement>(null);
  const gutter = useRef<HTMLDivElement>(null);
  const escaped = useRef(false);
  const pendingSelection = useRef<[number, number] | null>(null);
  const [cursor, setCursor] = useState({ line: 1, column: 1 });
  const lines = value === "" ? 1 : value.split("\n").length;

  useEffect(() => {
    const element = area.current;
    const selection = pendingSelection.current;
    if (element && selection) {
      element.setSelectionRange(selection[0], selection[1]);
      pendingSelection.current = null;
    }
  }, [value]);

  useEffect(() => {
    const element = area.current;
    if (!element || !jump) return;
    const start = lineStartOffset(element.value, jump.line);
    const lineEnd = element.value.indexOf("\n", start);
    element.focus();
    element.setSelectionRange(start, lineEnd === -1 ? element.value.length : lineEnd);
    const height = parseFloat(getComputedStyle(element).lineHeight) || 20;
    element.scrollTop = Math.max(0, (jump.line - 1) * height - element.clientHeight / 3);
  }, [jump]);

  function track() {
    const element = area.current;
    if (!element) return;
    const offset = element.selectionStart;
    const line = lineAt(element.value, offset);
    const column = offset - element.value.lastIndexOf("\n", offset - 1);
    setCursor({ line, column });
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Escape") {
      escaped.current = true;
      return;
    }
    if (event.key !== "Tab" || readOnly || escaped.current || event.altKey || event.ctrlKey || event.metaKey) {
      escaped.current = false;
      return;
    }
    event.preventDefault();
    const element = event.currentTarget;
    const { selectionStart: start, selectionEnd: end, value: text } = element;
    const blockStart = text.lastIndexOf("\n", start - 1) + 1;
    if (start === end && !event.shiftKey) {
      replaceRange(element, start, end, INDENT, onChange);
      pendingSelection.current = [start + INDENT.length, start + INDENT.length];
      return;
    }
    const blockEnd = end > start && text[end - 1] === "\n" ? end - 1 : end;
    const block = text.slice(blockStart, blockEnd);
    const changed = block
      .split("\n")
      .map((line) => (event.shiftKey ? line.replace(/^ {1,4}|^\t/, "") : INDENT + line))
      .join("\n");
    if (changed === block) return;
    replaceRange(element, blockStart, blockEnd, changed, onChange);
    if (start === end) {
      const removed = block.length - changed.length;
      const caret = Math.max(blockStart, start - removed);
      pendingSelection.current = [caret, caret];
    } else {
      pendingSelection.current = [blockStart, blockStart + changed.length];
    }
  }

  return (
    <div className="code-editor" data-readonly={readOnly || undefined} data-invalid={invalid || undefined}>
      <div className="code-body">
        <div className="code-gutter" ref={gutter} aria-hidden="true">
          {Array.from({ length: lines }, (_, index) => (
            <span key={index}>{index + 1}</span>
          ))}
        </div>
        <textarea
          ref={area}
          id={id}
          className="code-area"
          value={value}
          readOnly={readOnly}
          spellCheck={false}
          autoCapitalize="off"
          autoComplete="off"
          autoCorrect="off"
          wrap="off"
          aria-invalid={invalid || undefined}
          aria-describedby={describedBy}
          placeholder={"from volrix import Strategy\n\nclass MyStrategy(Strategy):\n    def init(self):\n        ...\n\n    def onCandleClose(self):\n        ..."}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={onKeyDown}
          onKeyUp={track}
          onClick={track}
          onSelect={track}
          onScroll={(event) => {
            if (gutter.current) gutter.current.scrollTop = event.currentTarget.scrollTop;
          }}
        />
      </div>
      <div className="code-status">
        <span>
          {lines.toLocaleString("en-IN")} line{lines === 1 ? "" : "s"} · Ln {cursor.line}, Col {cursor.column}
        </span>
        <span className="muted">{readOnly ? "Read only" : "Tab indents · Esc then Tab leaves the editor"}</span>
      </div>
    </div>
  );
}
