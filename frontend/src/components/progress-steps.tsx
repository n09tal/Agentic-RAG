import type { Progress } from "@/lib/api";

// complete: an answer was shown; ended: the run stopped with a reason; interrupted: the connection was lost.
export type Phase = "running" | "complete" | "ended" | "interrupted";

function Icon({ step, phase }: { step: Progress; phase: Phase }) {
  if (step.done) {
    return step.ok ? <span className="text-green-600">✓</span> : <span className="text-amber-600">✗</span>;
  }
  if (phase === "running") {
    return <span className="inline-block h-2 w-2 animate-pulse rounded-full bg-blue-500" />;
  }
  return <span className="text-red-600">✗</span>; // the run ended before this step did
}

/** The steps the agent actually took, as the backend reported them. */
export function ProgressSteps({ steps, phase }: { steps: Progress[]; phase: Phase }) {
  const waiting = phase === "running" && steps.every((step) => step.done);
  return (
    <ol className="flex flex-col gap-1 text-sm text-zinc-600 dark:text-zinc-400">
      {steps.map((step) => (
        <li key={step.step} className="flex items-center gap-2">
          <span className="flex w-4 justify-center">
            <Icon step={step} phase={phase} />
          </span>
          {step.message}
        </li>
      ))}
      {waiting && (
        <li className="flex items-center gap-2">
          <span className="flex w-4 justify-center">
            <span className="inline-block h-2 w-2 animate-pulse rounded-full bg-blue-500" />
          </span>
          {steps.length === 0 ? "Reading the question…" : "Deciding the next step…"}
        </li>
      )}
      {phase === "complete" && <li className="font-medium text-green-700 dark:text-green-500">Analysis complete</li>}
    </ol>
  );
}
