import { NexaMark } from "@/components/ui/NexaIcons";

interface NexaLogoProps {
  size?: "xs" | "sm" | "md" | "lg";
  showTag?: boolean;
  showWordmark?: boolean;
  framedMark?: boolean;
  className?: string;
}

export function NexaLogo({
  size = "md",
  showTag = true,
  showWordmark = true,
  framedMark = true,
  className = "",
}: NexaLogoProps) {
  const iconSize =
    size === "lg"
      ? "h-11 w-11"
      : size === "sm"
        ? "h-7 w-7"
        : size === "xs"
          ? "h-5 w-5"
          : "h-9 w-9";
  const wordSize =
    size === "lg"
      ? "text-xl"
      : size === "sm"
        ? "text-[15px]"
        : size === "xs"
          ? "text-xs"
          : "text-lg";

  return (
    <div className={`inline-flex items-center gap-2.5 ${className}`}>
      <NexaMark framed={framedMark} className={iconSize} />
      {showWordmark && (
        <div className="flex items-center gap-2">
          <span className={`${wordSize} font-bold tracking-tight text-white`}>
            NEXA<span className="text-cyan-300">-AI</span>
          </span>
          {showTag && (
            <span className="rounded-full border border-cyan-400/25 bg-cyan-400/10 px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.14em] text-cyan-200">
              Assistant
            </span>
          )}
        </div>
      )}
    </div>
  );
}
