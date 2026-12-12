import type { StackFrame } from "@/lib/api";
import { Muted } from "./ui";

/** Event attributes are free-form, so frames are checked before use. */
function framesOf(value: unknown): StackFrame[] {
  if (!Array.isArray(value)) return [];
  return value.filter(
    (frame): frame is StackFrame =>
      typeof frame === "object" &&
      frame !== null &&
      typeof (frame as StackFrame).file === "string",
  );
}

function Frames({ frames, markLast }: { frames: StackFrame[]; markLast?: boolean }) {
  return (
    <ol className="max-h-96 overflow-auto rounded-md border border-line bg-page py-2 font-mono text-xs">
      {frames.map((frame, index) => (
        <li
          key={index}
          className={`px-3 py-1 break-all ${markLast && index === frames.length - 1 ? "bg-mark" : ""}`}
        >
          {frame.file}:{frame.line}{" "}
          <span className="font-semibold">{frame.function}</span>
        </li>
      ))}
    </ol>
  );
}

export function StackTrace({ attributes }: { attributes: Record<string, unknown> }) {
  const own = framesOf(attributes.normalized_stack_frames);
  const all = framesOf(attributes.stack_frames);
  if (!all.length) return <Muted>This event has no stack trace.</Muted>;

  return (
    <div className="space-y-3">
      {own.length ? (
        <div>
          <p className="mb-1 text-sm text-muted">
            Frames in the repository, innermost last
          </p>
          <Frames frames={own} markLast />
        </div>
      ) : (
        <Muted>No frame points into the analyzed repository.</Muted>
      )}
      <details>
        <summary className="cursor-pointer text-sm text-accent">
          Full stack trace, including libraries ({all.length})
        </summary>
        <div className="mt-2">
          <Frames frames={all} />
        </div>
      </details>
    </div>
  );
}
