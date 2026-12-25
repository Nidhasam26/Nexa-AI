"use client";

import { useId } from "react";

export type MascotMood =
  | "idle"
  | "welcome"
  | "focused"
  | "typing_password"
  | "submitting"
  | "error";

interface NexaMascotProps {
  mood?: MascotMood;
  size?: "hero" | "compact" | "avatar";
  animate?: boolean;
  /** Retained for prop compatibility; idle/welcome remain static and clean. */
  floating?: boolean;
  className?: string;
}

export function NexaMascot({
  mood = "idle",
  size = "hero",
  animate,
  floating = false,
  className = "",
}: NexaMascotProps) {
  const isAvatar = size === "avatar";
  const isSubmitting = mood === "submitting";
  const allowMotion = animate ?? true;
  const isThinking = allowMotion && isSubmitting;
  void floating;
  const uid = useId().replace(/:/g, "");
  const eyeClipId = `${uid}-visor-clip`;

  const isPasswordHidden = mood === "typing_password";
  const isError = mood === "error";
  const isFocused = mood === "focused";

  const eyePrimary = isError
    ? "#fbbf24"
    : isPasswordHidden
      ? "#94a3b8"
      : "#38bdf8";
  const eyeHighlight = isError
    ? "#fef3c7"
    : isPasswordHidden
      ? "#e2e8f0"
      : "#e0f2fe";
  const accentStroke = isError
    ? "#f59e0b"
    : isSubmitting
      ? "#22d3ee"
      : "#38bdf8";

  const eyeGroupTransform = isPasswordHidden
    ? "translate(0px, 2px) scaleY(0.28)"
    : isFocused
      ? "translate(3.5px, 1.5px)"
      : "translate(0px, 0px)";

  const headTransform = isFocused
    ? "translate(2px, -1px) rotate(1.5deg)"
    : isPasswordHidden
      ? "translate(-1px, 2px) rotate(-1.5deg)"
      : isError
        ? "rotate(-2deg)"
        : "translate(0px, 0px)";

  const wrapperSize = isAvatar
    ? "h-8 w-8 rounded-lg border border-slate-400/25 bg-[#0b1326] p-0.5"
    : size === "compact"
      ? "h-11 w-11"
      : "h-56 w-56 sm:h-64 sm:w-64";

  return (
    <div
      data-testid={`nexa-mascot-${size}`}
      data-mood={mood}
      data-thinking={isThinking ? "true" : "false"}
      data-breathing={isThinking ? "true" : "false"}
      data-floating="false"
      className={`relative inline-flex select-none items-center justify-center ${wrapperSize} ${
        isThinking ? "nexa-robot-thinking" : ""
      } ${className}`}
      aria-hidden="true"
    >
      <svg
        viewBox={isAvatar ? "38 14 184 146" : "24 14 212 246"}
        fill="none"
        className="relative h-full w-full"
      >
        <defs>
          <clipPath id={eyeClipId}>
            <rect x="68" y="54" width="124" height="80" rx="34" />
          </clipPath>
        </defs>

        {!isAvatar && (
          <>
            {/* Crisp flat stabilizers */}
            <rect
              x="46"
              y="186"
              width="18"
              height="42"
              rx="8"
              fill="#111a30"
              stroke="#334155"
              strokeWidth="1.5"
            />
            <rect
              x="196"
              y="186"
              width="18"
              height="42"
              rx="8"
              fill="#111a30"
              stroke="#334155"
              strokeWidth="1.5"
            />

            {/* Flat geometric torso */}
            <path
              d="M 84 166 C 84 159, 91 154, 98 154 L 162 154 C 169 154, 176 159, 176 166 L 168 228 C 167 238, 159 245, 148 245 L 112 245 C 101 245, 93 238, 92 228 Z"
              fill="#111a30"
              stroke="#334155"
              strokeWidth="1.6"
            />

            {/* Minimal geometric N-nexus hex badge */}
            <polygon
              points="130,178 146,187 146,205 130,214 114,205 114,187"
              fill="#070d1d"
              stroke={accentStroke}
              strokeOpacity="0.85"
              strokeWidth="1.5"
            />
            <path
              d="M 123 201 L 123 189 L 137 201 L 137 189"
              stroke="#38bdf8"
              strokeWidth="1.8"
              strokeLinecap="round"
              strokeLinejoin="round"
            />

            {/* Neck connector */}
            <rect
              x="114"
              y="142"
              width="32"
              height="14"
              rx="6"
              fill="#0b1326"
              stroke="#334155"
              strokeWidth="1.4"
            />
          </>
        )}

        {/* Head & Visor Group */}
        <g
          className="nexa-mascot-transition"
          style={{
            transformBox: "view-box",
            transformOrigin: "130px 142px",
            transform: headTransform,
          }}
        >
          {/* Antenna */}
          <line
            x1="130"
            y1="29"
            x2="130"
            y2="44"
            stroke="#475569"
            strokeWidth="3"
            strokeLinecap="round"
          />
          <circle
            cx="130"
            cy="23"
            r="4.5"
            fill={isError ? "#fbbf24" : "#38bdf8"}
            stroke="#0f172a"
            strokeWidth="1.2"
          />

          {/* Side acoustic pods */}
          <rect
            x="46"
            y="76"
            width="12"
            height="38"
            rx="6"
            fill="#0f172a"
            stroke="#334155"
            strokeWidth="1.4"
          />
          <line
            x1="52"
            y1="86"
            x2="52"
            y2="104"
            stroke={accentStroke}
            strokeWidth="2"
            strokeLinecap="round"
          />
          <rect
            x="202"
            y="76"
            width="12"
            height="38"
            rx="6"
            fill="#0f172a"
            stroke="#334155"
            strokeWidth="1.4"
          />
          <line
            x1="208"
            y1="86"
            x2="208"
            y2="104"
            stroke={accentStroke}
            strokeWidth="2"
            strokeLinecap="round"
          />

          {/* Crisp flat chassis */}
          <rect
            x="56"
            y="42"
            width="148"
            height="104"
            rx="44"
            fill="#111a30"
            stroke={isThinking ? "#38bdf8" : "#334155"}
            strokeWidth="1.8"
          />

          {/* Dark OLED visor */}
          <rect
            x="68"
            y="54"
            width="124"
            height="80"
            rx="34"
            fill="#070d1d"
            stroke="#1e293b"
            strokeWidth="1.4"
          />

          {/* Eyes */}
          <g clipPath={`url(#${eyeClipId})`}>
            <g
              className="nexa-mascot-eye-transition"
              style={{
                transformBox: "view-box",
                transformOrigin: "130px 88px",
                transform: eyeGroupTransform,
              }}
            >
              <rect x="94" y="74" width="20" height="28" rx="9" fill={eyePrimary} />
              {!isPasswordHidden && (
                <circle cx="101" cy="82" r="3" fill={eyeHighlight} />
              )}
              <rect x="146" y="74" width="20" height="28" rx="9" fill={eyePrimary} />
              {!isPasswordHidden && (
                <circle cx="153" cy="82" r="3" fill={eyeHighlight} />
              )}
            </g>
          </g>

          {/* Status expression line */}
          {isError ? (
            <path
              d="M 118 117 Q 130 113 142 117"
              stroke="#fbbf24"
              strokeWidth="2.2"
              strokeLinecap="round"
            />
          ) : isPasswordHidden ? (
            <path
              d="M 121 115 L 139 115"
              stroke="#94a3b8"
              strokeWidth="2.2"
              strokeLinecap="round"
            />
          ) : (
            <path
              d="M 118 114 Q 130 120 142 114"
              stroke={accentStroke}
              strokeWidth="2.2"
              strokeLinecap="round"
            />
          )}
        </g>
      </svg>
    </div>
  );
}
