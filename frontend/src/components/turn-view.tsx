import { AnswerView } from "@/components/answer-view";
import { ProgressSteps } from "@/components/progress-steps";
import type { ProductRef } from "@/lib/api";
import type { Turn } from "@/lib/conversation";

/** One question of the conversation: what was asked, the steps the agent took, and its answer. */
export function TurnView({ turn, onChoose }: { turn: Turn; onChoose?: (product: ProductRef) => void }) {
  return (
    <article className="flex flex-col gap-4 border-t border-zinc-200 pt-6 dark:border-zinc-800">
      <div className="rounded-md bg-zinc-100 p-3 dark:bg-zinc-900">
        <p className="font-medium">{turn.question}</p>
        {turn.choice && <p className="text-sm text-zinc-500">Chosen product: {turn.choice.title}</p>}
      </div>
      <ProgressSteps steps={turn.steps} phase={turn.phase} />
      {turn.error && <p className="text-sm text-red-600">{turn.error}</p>}
      {turn.result && <AnswerView result={turn.result} picked={turn.picked} onChoose={onChoose} />}
    </article>
  );
}
