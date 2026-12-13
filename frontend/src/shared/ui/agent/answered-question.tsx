/** Answered ask_user question: the question, then the chosen answer with a check. */

/** Show the confirmed choice in place of the user's bubble in the transcript. */
export function AnsweredQuestion({ question, answer }: { question: string; answer: string }) {
  return (
    <dl className="w-full rounded-lg border border-border bg-card px-3 py-2.5 text-start wrap-anywhere">
      <dt dir="auto" className="text-xs leading-snug text-balance text-muted-foreground">
        {question}
      </dt>
      <dd className="mt-2 flex items-start gap-2.5 text-sm font-medium leading-snug text-foreground">
        {/* The Feather check, shared with the Mac app's startup timeline. */}
        <svg
          viewBox="0 0 24 24"
          aria-hidden
          className="size-5 shrink-0 fill-none stroke-current text-primary"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <path d="M3 11.4Q6.6 12.4 9.1 18.3C12.2 12.8 16.2 7.7 21 5.3" strokeWidth={2.65} />
          <path d="M14.8 17.8Q17 14.1 20.4 12" strokeWidth={2} opacity={0.72} />
        </svg>
        <span dir="auto" className="min-w-0 text-pretty">
          {answer}
        </span>
      </dd>
    </dl>
  );
}
