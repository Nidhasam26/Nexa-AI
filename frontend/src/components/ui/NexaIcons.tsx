import { type SVGProps, useId } from "react";

type IconProps = SVGProps<SVGSVGElement>;

const MARK_SIZE_MAP = {
  xs: "h-4 w-4",
  sm: "h-6 w-6",
  md: "h-7 w-7",
  lg: "h-9 w-9",
} as const;

export function NexaMark({
  size,
  framed = true,
  className,
}: {
  size?: keyof typeof MARK_SIZE_MAP;
  framed?: boolean;
  className?: string;
}) {
  const gradId = useId().replace(/:/g, "");
  const resolvedClass = className ?? (size ? MARK_SIZE_MAP[size] : "h-7 w-7");

  return (
    <svg
      viewBox="0 0 28 28"
      fill="none"
      aria-hidden="true"
      className={`aspect-square shrink-0 ${resolvedClass}`}
    >
      <defs>
        <linearGradient
          id={`${gradId}-stroke`}
          x1="7"
          y1="7"
          x2="21"
          y2="21"
          gradientUnits="userSpaceOnUse"
        >
          <stop offset="0%" stopColor="#38BDF8" />
          <stop offset="50%" stopColor="#22D3EE" />
          <stop offset="100%" stopColor="#3B82F6" />
        </linearGradient>
        <linearGradient
          id={`${gradId}-frame`}
          x1="2"
          y1="2"
          x2="26"
          y2="26"
          gradientUnits="userSpaceOnUse"
        >
          <stop offset="0%" stopColor="rgba(56,189,248,0.48)" />
          <stop offset="100%" stopColor="rgba(59,130,246,0.22)" />
        </linearGradient>
      </defs>
      {framed && (
        <rect
          x="1"
          y="1"
          width="26"
          height="26"
          rx="7"
          className="fill-slate-900 dark:fill-[#080E1E]"
          stroke={`url(#${gradId}-frame)`}
          strokeWidth="1.15"
        />
      )}
      {/* Secondary reasoning link forming an interconnected N-nexus */}
      <path
        d="M8.5 19.5L14 14L19.5 8.5"
        stroke="#38BDF8"
        strokeOpacity="0.28"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
      {/* Crisp geometric N silhouette */}
      <path
        d="M8.5 19.75V8.25L19.5 19.75V8.25"
        stroke={`url(#${gradId}-stroke)`}
        strokeWidth="2.35"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      {/* Knowledge anchor vertices */}
      <circle cx="8.5" cy="8.25" r="1.65" fill="#E0F2FE" />
      <circle cx="19.5" cy="19.75" r="1.65" fill="#93C5FD" />
      <circle cx="14" cy="14" r="1.45" fill="#22D3EE" />
    </svg>
  );
}

export function IconOverview(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <rect x="3" y="3" width="6" height="6" rx="1.5" />
      <rect x="11" y="3" width="6" height="6" rx="1.5" />
      <rect x="3" y="11" width="6" height="6" rx="1.5" />
      <rect x="11" y="11" width="6" height="6" rx="1.5" />
    </svg>
  );
}

export function IconChat(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <path
        d="M4 5.5A2.5 2.5 0 0 1 6.5 3h7A2.5 2.5 0 0 1 16 5.5v6A2.5 2.5 0 0 1 13.5 14H8l-4 3v-3.5a2.5 2.5 0 0 1 0-1v-7Z"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function IconAgents(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <circle cx="10" cy="6.5" r="2.75" />
      <path d="M4.5 16.5a5.5 5.5 0 0 1 11 0" strokeLinecap="round" />
      <path d="M15 4.5l1.5 1.5M3.5 6L5 4.5" strokeLinecap="round" />
    </svg>
  );
}

export function IconKnowledge(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <ellipse cx="10" cy="5.5" rx="6" ry="2.5" />
      <path d="M4 5.5v4.5c0 1.38 2.69 2.5 6 2.5s6-1.12 6-2.5V5.5" />
      <path d="M4 10v4.5C4 15.88 6.69 17 10 17s6-1.12 6-2.5V10" />
    </svg>
  );
}

export function IconRules(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <circle cx="5" cy="5" r="2" />
      <circle cx="15" cy="10" r="2" />
      <circle cx="5" cy="15" r="2" />
      <path d="M7 5h3.5A2.5 2.5 0 0 1 13 7.5V10m-6 5h3.5A2.5 2.5 0 0 0 13 12.5V10" strokeLinecap="round" />
    </svg>
  );
}

export function IconActivity(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <path d="M3 10h3l2-5 4 10 2-5h3" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function IconAccount(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <circle cx="10" cy="6.75" r="2.75" />
      <path d="M4.5 16.5a5.5 5.5 0 0 1 11 0" strokeLinecap="round" />
    </svg>
  );
}

export function IconAdmin(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <path
        d="M10 2.75 4.75 5v4.6c0 3.45 2.2 6.45 5.25 7.65 3.05-1.2 5.25-4.2 5.25-7.65V5L10 2.75Z"
        strokeLinejoin="round"
      />
      <circle cx="10" cy="9.75" r="1.75" />
    </svg>
  );
}

export function IconShieldCheck(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <path
        d="M10 2.5 4.5 4.8v4.7c0 3.7 2.35 6.85 5.5 8 3.15-1.15 5.5-4.3 5.5-8V4.8L10 2.5Z"
        strokeLinejoin="round"
      />
      <path d="m7.5 10 1.7 1.7 3.3-3.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function IconTool(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <path
        d="M12.5 3.5a3.7 3.7 0 0 0-4.6 4.6L4 12l4 4 3.9-3.9a3.7 3.7 0 0 0 4.6-4.6l-2.1 2.1-2-2 2.1-2.1Z"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function IconPanel(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" {...props}>
      <rect x="2.75" y="3.5" width="14.5" height="13" rx="2" />
      <path d="M12.25 3.5v13" />
    </svg>
  );
}

export function IconPlus(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.75} aria-hidden="true" {...props}>
      <path d="M10 4.5v11M4.5 10h11" strokeLinecap="round" />
    </svg>
  );
}

export function IconArrowRight(props: IconProps) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth={1.7} aria-hidden="true" {...props}>
      <path d="M4.5 10h11m-4.25-4.25L15.5 10l-4.25 4.25" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
