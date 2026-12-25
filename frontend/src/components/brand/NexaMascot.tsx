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
  /** Gentle optional float limited strictly to empty welcome contexts. */
  floating?: boolean;
  className?: string;
}

export function NexaMascot({
  mood = "welcome",
  size = "hero",
  animate,
  floating = false,
  className = "",
}: NexaMascotProps) {
  const isAvatar = size === "avatar";
  const isSubmitting = mood === "submitting";
  const allowMotion = animate ?? true;
  // Requirement 5: static during idle; subtle breathing glow ONLY during active
  // thinking/retrieval/reasoning (submitting); optional gentle float ONLY on welcome.
  const isBreathingActive = allowMotion && isSubmitting;
  const shouldFloat = allowMotion && floating && !isAvatar && !isSubmitting && mood !== "error";
  const uid = useId().replace(/:/g, "");
  const ids = {
    aura: `${uid}-aura`,
    shell: `${uid}-shell`,
    visor: `${uid}-visor`,
    trim: `${uid}-trim`,
    coreGlow: `${uid}-core`,
    orbital: `${uid}-orbital`,
    eyeGlow: `${uid}-eye`,
  };

  const isPasswordHidden = mood === "typing_password";
  const isError = mood === "error";
  const isFocused = mood === "focused";

  const eyePrimary = isError
    ? "#fbbf24"
    : isPasswordHidden
      ? "#a78bfa"
      : "#38bdf8";
  const eyeHighlight = isError
    ? "#fef3c7"
    : isPasswordHidden
      ? "#ddd6fe"
      : "#e0f2fe";
  const coreTint = isError
    ? "#f59e0b"
    : isSubmitting
      ? "#a78bfa"
      : "#22d3ee";

  // Eye transform: attentive slight lean toward the right-hand form on focus,
  // privacy shutter compression when password is hidden.
  const eyeGroupTransform = isPasswordHidden
    ? "translate(0px, 2px) scaleY(0.28)"
    : isFocused
      ? "translate(3.5px, 1.5px)"
      : "translate(0px, 0px)";

  const headTransform = isFocused
    ? "translate(2px, -1px) rotate(1.8deg)"
    : isPasswordHidden
      ? "translate(-1px, 2px) rotate(-1.5deg)"
      : isError
        ? "rotate(-2deg)"
        : "translate(0px, 0px)";

  const eyeGroupStyle = {
    transformBox: "view-box" as const,
    transformOrigin: "130px 88px",
    transform: eyeGroupTransform,
  };

  const headStyle = {
    transformBox: "view-box" as const,
    transformOrigin: "130px 142px",
    transform: headTransform,
  };

  const wrapperSize = isAvatar
    ? "h-8 w-8 rounded-lg border border-cyan-400/30 bg-[#090f20] p-0.5 shadow-xs"
    : size === "compact"
      ? "h-20 w-20 sm:h-24 sm:w-24"
      : "h-64 w-64 sm:h-72 sm:w-72";

  return (
    <div
      data-testid={`nexa-mascot-${size}`}
      data-mood={mood}
      data-breathing={isBreathingActive ? "true" : "false"}
      data-floating={shouldFloat ? "true" : "false"}
      className={`relative inline-flex select-none items-center justify-center ${wrapperSize} ${className}`}
      aria-hidden="true"
    >
      {/* Subtle breathing glow ONLY during active thinking, retrieval, or reasoning */}
      {isBreathingActive && (
        <div
          className={`nexa-mascot-breathing-glow pointer-events-none absolute rounded-full blur-xl ${
            isAvatar ? "-inset-1 bg-cyan-400/35" : "inset-3 bg-cyan-400/24"
          }`}
        />
      )}
      {!isAvatar && !isBreathingActive && (
        <div
          className={`pointer-events-none absolute inset-4 rounded-full blur-2xl transition-colors duration-300 ${
            isError ? "bg-amber-400/14" : "bg-cyan-400/12"
          }`}
        />
      )}

      <svg
        viewBox={isAvatar ? "38 14 184 146" : "0 0 260 276"}
        fill="none"
        className={
          isAvatar
            ? "relative h-full w-full"
            : "relative h-full w-full overflow-visible drop-shadow-[0_18px_35px_rgba(2,6,23,0.75)]"
        }
      >
        <defs>
          <radialGradient id={ids.aura} cx="50%" cy="46%" r="50%">
            <stop offset="0%" stopColor={coreTint} stopOpacity="0.28" />
            <stop offset="58%" stopColor="#3b82f6" stopOpacity="0.09" />
            <stop offset="100%" stopColor="#060a16" stopOpacity="0" />
          </radialGradient>

          <linearGradient id={ids.shell} x1="65" y1="38" x2="195" y2="245" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#26344f" />
            <stop offset="48%" stopColor="#131d36" />
            <stop offset="100%" stopColor="#0a1122" />
          </linearGradient>

          <linearGradient id={ids.visor} x1="80" y1="54" x2="180" y2="136" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#040814" />
            <stop offset="65%" stopColor="#070e20" />
            <stop offset="100%" stopColor="#0b152c" />
          </linearGradient>

          <linearGradient id={ids.trim} x1="56" y1="42" x2="204" y2="240" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#38bdf8" stopOpacity="0.7" />
            <stop offset="50%" stopColor="#3b82f6" stopOpacity="0.45" />
            <stop offset="100%" stopColor="#8b5cf6" stopOpacity="0.55" />
          </linearGradient>

          <linearGradient id={ids.orbital} x1="26" y1="40" x2="234" y2="228" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#38bdf8" stopOpacity="0.45" />
            <stop offset="50%" stopColor="#8b5cf6" stopOpacity="0.35" />
            <stop offset="100%" stopColor="#38bdf8" stopOpacity="0.15" />
          </linearGradient>

          <radialGradient id={ids.coreGlow} cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor={coreTint} stopOpacity="0.9" />
            <stop offset="100%" stopColor="#3b82f6" stopOpacity="0" />
          </radialGradient>

          <filter id={ids.eyeGlow} x="-35%" y="-35%" width="170%" height="170%">
            <feGaussianBlur stdDeviation="2.6" result="blur" />
            <feMerge>
              <feMergeNode in="blur" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
        </defs>

        {/* Soft radial atmosphere */}
        <circle cx="130" cy="136" r="112" fill={`url(#${ids.aura})`} />

        {/* Orbital knowledge halo behind figure (static in idle) */}
        {size === "hero" && (
          <g>
            <circle
              cx="130"
              cy="136"
              r="98"
              stroke={`url(#${ids.orbital})`}
              strokeWidth="1"
              strokeDasharray="6 8"
            />
            <circle cx="130" cy="38" r="2.6" fill="#38bdf8" fillOpacity="0.8" />
            <circle cx="215" cy="184" r="2.4" fill="#a78bfa" fillOpacity="0.75" />
            <circle cx="45" cy="184" r="2.2" fill="#22d3ee" fillOpacity="0.7" />
          </g>
        )}

        {/* Ground levitation shadow */}
        {!isAvatar && (
          <ellipse
            cx="130"
            cy="262"
            rx="52"
            ry="8"
            fill="#020617"
            opacity="0.42"
          />
        )}

        {/* Companion group: gentle float on welcome screen only; static during idle */}
        <g className={shouldFloat ? "nexa-mascot-float" : undefined}>
          {/* Torso, suspended stabilizers & reactor rendered in hero/compact only */}
          {!isAvatar && (
            <>
              <g
                className="nexa-mascot-transition"
                style={{
                  transform: isFocused ? "translate(2px, -3px)" : "translate(0px, 0px)",
                }}
              >
            <rect
              x="44"
              y="186"
              width="20"
              height="44"
              rx="10"
              fill={`url(#${ids.shell})`}
              stroke={`url(#${ids.trim})`}
              strokeWidth="1.25"
            />
            <rect x="51" y="198" width="6" height="18" rx="3" fill={coreTint} fillOpacity="0.45" />

            <rect
              x="196"
              y="186"
              width="20"
              height="44"
              rx="10"
              fill={`url(#${ids.shell})`}
              stroke={`url(#${ids.trim})`}
              strokeWidth="1.25"
            />
            <rect x="203" y="198" width="6" height="18" rx="3" fill={coreTint} fillOpacity="0.45" />
          </g>

          {/* Torso chassis */}
          <path
            d="M 84 166 C 84 159, 91 154, 98 154 L 162 154 C 169 154, 176 159, 176 166 L 168 228 C 167 238, 159 245, 148 245 L 112 245 C 101 245, 93 238, 92 228 Z"
            fill={`url(#${ids.shell})`}
            stroke={`url(#${ids.trim})`}
            strokeWidth="1.4"
          />

          {/* Metallic shoulder highlight & torso seam */}
          <path
            d="M 98 158 L 162 158"
            stroke="#e2e8f0"
            strokeOpacity="0.18"
            strokeWidth="1.5"
            strokeLinecap="round"
          />
          <path
            d="M 102 224 L 158 224"
            stroke="#38bdf8"
            strokeOpacity="0.24"
            strokeWidth="1"
            strokeLinecap="round"
          />

          {/* Knowledge Core Hexagon Reactor */}
          <g className={isBreathingActive ? "nexa-mascot-breathing-glow" : undefined}>
            <circle cx="130" cy="196" r="22" fill={`url(#${ids.coreGlow})`} fillOpacity="0.32" />
            <polygon
              points="130,178 146,187 146,205 130,214 114,205 114,187"
              fill="#060b18"
              stroke={coreTint}
              strokeOpacity="0.7"
              strokeWidth="1.4"
            />
            {/* Three connected knowledge nodes inside reactor */}
            <path
              d="M 123 200 L 130 189 L 137 200 L 123 200 Z"
              stroke="#38bdf8"
              strokeOpacity="0.8"
              strokeWidth="1.25"
              strokeLinejoin="round"
            />
            <circle cx="130" cy="189" r="2.2" fill="#e0f2fe" />
            <circle cx="123" cy="200" r="2" fill="#38bdf8" />
            <circle cx="137" cy="200" r="2" fill="#a78bfa" />
          </g>
            </>
          )}

          {!isAvatar && (
            <>
              <rect
                x="114"
                y="142"
                width="32"
                height="14"
                rx="6"
                fill="#0b1224"
                stroke="rgba(148,163,184,0.28)"
                strokeWidth="1.2"
              />
              <line x1="119" y1="149" x2="141" y2="149" stroke="#38bdf8" strokeOpacity="0.35" strokeWidth="1.2" />
            </>
          )}

          {/* Expressive Head & Visor Group */}
          <g className="nexa-mascot-transition" style={headStyle}>
            {/* Top neural antenna beacon */}
            <line
              x1="130"
              y1="28"
              x2="130"
              y2="44"
              stroke="#64748b"
              strokeWidth="3"
              strokeLinecap="round"
            />
            <circle
              cx="130"
              cy="22"
              r="7.5"
              fill={isError ? "#fbbf24" : isSubmitting ? "#a78bfa" : "#38bdf8"}
              fillOpacity="0.28"
              className={isBreathingActive ? "nexa-mascot-breathing-glow" : undefined}
            />
            <circle
              cx="130"
              cy="22"
              r="4"
              fill={isError ? "#fef3c7" : "#67e8f9"}
              stroke="#a78bfa"
              strokeOpacity="0.65"
              strokeWidth="1"
            />

            {/* Side acoustic pods */}
            <rect
              x="46"
              y="76"
              width="12"
              height="38"
              rx="6"
              fill="#111a31"
              stroke={`url(#${ids.trim})`}
              strokeWidth="1.25"
            />
            <line x1="52" y1="86" x2="52" y2="104" stroke="#22d3ee" strokeWidth="2" strokeLinecap="round" />

            <rect
              x="202"
              y="76"
              width="12"
              height="38"
              rx="6"
              fill="#111a31"
              stroke={`url(#${ids.trim})`}
              strokeWidth="1.25"
            />
            <line x1="208" y1="86" x2="208" y2="104" stroke="#22d3ee" strokeWidth="2" strokeLinecap="round" />

            {/* Sculpted brushed-titanium dome head */}
            <rect
              x="56"
              y="42"
              width="148"
              height="104"
              rx="46"
              fill={`url(#${ids.shell})`}
              stroke={`url(#${ids.trim})`}
              strokeWidth="1.5"
            />
            {/* Top specular crest highlight */}
            <path
              d="M 88 47 C 110 43, 150 43, 172 47"
              stroke="#ffffff"
              strokeOpacity="0.2"
              strokeWidth="1.8"
              strokeLinecap="round"
            />

            {/* Obsidian glass OLED visor */}
            <rect
              x="68"
              y="54"
              width="124"
              height="80"
              rx="34"
              fill={`url(#${ids.visor})`}
              stroke="rgba(56,189,248,0.28)"
              strokeWidth="1.2"
            />

            {/* Visor glass diagonal sheen */}
            <path
              d="M 84 62 L 114 62 L 88 118 L 74 118 C 72 95, 76 74, 84 62 Z"
              fill="#ffffff"
              fillOpacity="0.04"
            />

            {/* Eyes */}
            <g>
              <g
                filter={`url(#${ids.eyeGlow})`}
                className="nexa-mascot-eye-transition"
                style={eyeGroupStyle}
              >
                {/* Left eye */}
                <rect
                  x="94"
                  y="74"
                  width="20"
                  height="28"
                  rx="10"
                  fill={eyePrimary}
                />
                {!isPasswordHidden && (
                  <circle cx="101" cy="82" r="3.4" fill={eyeHighlight} fillOpacity="0.95" />
                )}

                {/* Right eye */}
                <rect
                  x="146"
                  y="74"
                  width="20"
                  height="28"
                  rx="10"
                  fill={eyePrimary}
                />
                {!isPasswordHidden && (
                  <circle cx="153" cy="82" r="3.4" fill={eyeHighlight} fillOpacity="0.95" />
                )}
              </g>
            </g>

            {/* Active iris indicator shown only while thinking/retrieving/reasoning */}
            {isSubmitting && (
              <g opacity="0.85">
                <circle
                  cx="104"
                  cy="88"
                  r="14"
                  stroke="#a78bfa"
                  strokeWidth="1.3"
                  strokeDasharray="6 4"
                />
                <circle
                  cx="156"
                  cy="88"
                  r="14"
                  stroke="#38bdf8"
                  strokeWidth="1.3"
                  strokeDasharray="6 4"
                />
              </g>
            )}

            {/* Friendly subtle acoustic smile / state line */}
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
                stroke="#a78bfa"
                strokeOpacity="0.85"
                strokeWidth="2.2"
                strokeLinecap="round"
              />
            ) : (
              <path
                d="M 117 113 Q 130 121 143 113"
                stroke={isSubmitting ? "#a78bfa" : "#22d3ee"}
                strokeOpacity="0.9"
                strokeWidth="2.4"
                strokeLinecap="round"
              />
            )}
          </g>
        </g>
      </svg>
    </div>
  );
}
