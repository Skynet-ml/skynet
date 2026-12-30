import { cn } from "@/shared/lib/utils";
import { Check } from "@/shared/ui/icons";

export interface SampleScreenState {
  view: "home" | "app";
  checked: number[];
  typed: string;
  touch: { x: number; y: number } | null;
}

export const FIRST_SCREEN: SampleScreenState = {
  view: "app",
  checked: [0],
  typed: "",
  touch: null,
};

const ROWS_FROM = 0.3;
const ROW = 0.12;

/** What a tap does in the drawn app: the icons open it, and a row gets its check. */
export function touchSample(state: SampleScreenState, touch: { x: number; y: number }) {
  if (state.view === "home") return { ...state, touch, view: "app" as const };
  const row = Math.floor((touch.y - ROWS_FROM) / ROW);
  if (row < 0 || row > 3) return { ...state, touch };
  const checked = state.checked.includes(row)
    ? state.checked.filter((item) => item !== row)
    : [...state.checked, row];
  return { ...state, touch, checked };
}

/** A drawn phone screen. It stands in for the live picture of the device. */
export function SampleScreen({
  state: { view, checked, typed, touch },
  words,
  he,
}: {
  state: SampleScreenState;
  words: { app: string; search: string; rows: string[]; home: string[] };
  he: boolean;
}) {
  return (
    <div
      dir={he ? "rtl" : "ltr"}
      className="absolute [container-type:size] inset-0 text-foreground"
    >
      {view === "home" ? (
        <div className="grid grid-cols-3 gap-[6cqmin] bg-[var(--surface-3)] p-[8cqmin] pt-[20cqmin] h-full content-start">
          {words.home.map((name) => (
            <span key={name} className="flex flex-col items-center gap-1 text-[4cqmin]">
              <span className="aspect-square w-full bg-primary-fill/70" />
              {name}
            </span>
          ))}
        </div>
      ) : (
        <>
          <p className="absolute inset-x-[6%] top-[8%] text-[8cqmin] font-semibold">{words.app}</p>
          <p className="absolute inset-x-[6%] top-[18%] flex h-[8%] items-center bg-[var(--surface-3)] px-[4%] text-[4.5cqmin]">
            <span className={cn("truncate", !typed && "text-muted-foreground")} dir="auto">
              {typed || words.search}
            </span>
          </p>
          {words.rows.map((name, row) => (
            <p
              key={name}
              className="absolute inset-x-[6%] flex items-center justify-between border-b border-border text-[5cqmin]"
              style={{ top: `${(ROWS_FROM + ROW * row) * 100}%`, height: `${ROW * 100}%` }}
            >
              <span className={cn("truncate", checked.includes(row) && "text-muted-foreground")}>
                {name}
              </span>
              <span className="flex size-[7cqmin] shrink-0 items-center justify-center border border-border">
                {checked.includes(row) && <Check className="size-[5cqmin]" />}
              </span>
            </p>
          ))}
        </>
      )}
      {touch && (
        <span
          key={`${touch.x} ${touch.y}`}
          className="pointer-events-none absolute size-6 -translate-x-1/2 -translate-y-1/2 rounded-full bg-primary-fill/40 animate-out fade-out fill-mode-forwards duration-250 motion-reduce:hidden"
          style={{ left: `${touch.x * 100}%`, top: `${touch.y * 100}%` }}
        />
      )}
    </div>
  );
}

/** A small drawing of the same screen, for the picture in the message box. */
export function samplePicture(): string {
  const rows = [70, 110, 150, 190]
    .map((y) => `<rect x="12" y="${y}" width="96" height="22" fill="#ddd8d5"/>`)
    .join("");
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="120" height="250"><rect width="120" height="250" fill="#faf9f9"/><rect x="12" y="24" width="60" height="14" fill="#6b6260"/>${rows}</svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}
