import { BackendStatus } from "@/components/backend-status";
import { Chat } from "@/components/chat";

export default function Home() {
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-6 px-6 py-16">
      <div className="flex flex-col gap-2">
        <h1 className="text-3xl font-semibold">Amazon Review Analysis Assistant</h1>
        <p className="text-zinc-600 dark:text-zinc-400">
          Ask about headphones. An agent looks up review counts and finds supporting reviews, and every answer is
          checked against them before it is shown.
        </p>
        <BackendStatus />
      </div>
      <Chat />
    </main>
  );
}