"use client";

import { useEffect, useRef } from "react";
import type { Snippet } from "@/lib/api";

/** Source of one symbol with line numbers, scrolled to the first marked line. */
export function CodeSnippet({
  snippet,
  marked = [],
}: {
  snippet: Snippet;
  marked?: number[];
}) {
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const line = box.current?.querySelector<HTMLElement>("[data-marked]");
    if (box.current && line) {
      box.current.scrollTop = line.offsetTop - box.current.clientHeight / 3;
    }
  }, []);

  return (
    <div>
      <div
        ref={box}
        tabIndex={0}
        role="region"
        aria-label={`Source of ${snippet.symbol_id}`}
        className="relative max-h-96 overflow-auto rounded-md border border-line bg-page py-2 font-mono text-xs leading-5"
      >
        <div className="w-max min-w-full">
          {snippet.source.split("\n").map((text, index) => {
            const number = snippet.start_line + index;
            const isMarked = marked.includes(number);
            return (
              <div
                key={number}
                data-marked={isMarked || undefined}
                className={`flex ${isMarked ? "bg-mark" : ""}`}
              >
                <span
                  aria-hidden
                  className="w-12 shrink-0 pr-3 text-right text-muted select-none"
                >
                  {number}
                </span>
                <code className="pr-4 whitespace-pre">{text}</code>
              </div>
            );
          })}
        </div>
      </div>
      {snippet.truncated && (
        <p className="mt-1 text-xs text-muted">
          Cut off; the code goes on to line {snippet.end_line}.
        </p>
      )}
    </div>
  );
}
