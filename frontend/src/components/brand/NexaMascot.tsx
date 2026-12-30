"use client";

import { useEffect, useId, useRef, useState } from "react";

const MAX_EYE_TRACK_PX = 2.5;

export type MascotMood =
  | "idle"
  | "welcome"
  | "typing"
  | "focused"
  | "typing_password"
  | "thinking"
  | "retrieving"
  | "reasoning"
  | "generating"
  | "success"
  | "error"
  | "cancelled"
  | "submitting";

interface NexaMascotProps {
  mood?: MascotMood;
  size?: "hero" | "compact" | "companion" | "avatar";
  animate?: boolean;
  /** Enables gentle vertical float in calm states (idle/welcome). */
  floating?: boolean;
  /** Normalized -1..1 horizontal gaze target used when mood === "typing". */
  gazeHint?: number;
  className?: string;
}

export function NexaMascot({
  mood = "idle",
  size = "hero",
  animate,
  floating = false,
  gazeHint = 0,
  className = "",
}: NexaMascotProps) {
  const isAvatar = size === "avatar";
  const [prefersReducedMotion, setPrefersReducedMotion] = useState(false);

  useEffect(() => {
    if (
      typeof window === "undefined" ||
      typeof window.matchMedia !== "function"
    ) {
      return;
    }
    const reducedMedia = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setPrefersReducedMotion(reducedMedia.matches);
    sync();
    reducedMedia.addEventListener?.("change", sync);
    return () => {
      reducedMedia.removeEventListener?.("change", sync);
    };
  }, []);

  const allowMotion = (animate ?? true) && !prefersReducedMotion;

  // CSS `transform-box: view-box` resolves pixel origins from the viewBox top-left
  const vbOriginX = isAvatar ? 38 : 24;
  const vbOriginY = 14;
  const vbOrigin = (svgX: number, svgY: number): string =>
    `${svgX - vbOriginX}px ${svgY - vbOriginY}px`;

  const isPasswordHidden = mood === "typing_password";
  const isError = mood === "error";
  const isFocused = mood === "focused";
  const isTyping = mood === "typing";
  const isThinkingState = mood === "thinking" || mood === "submitting";
  const isRetrieving = mood === "retrieving";
  const isReasoning = mood === "reasoning";
  const isGenerating = mood === "generating";
  const isSuccess = mood === "success";
  const isCancelled = mood === "cancelled";
  const isWelcome = mood === "welcome";
  const isIdle = mood === "idle";

  const isActiveProcessing =
    isThinkingState || isRetrieving || isReasoning || isGenerating;
  const isThinkingAttr = allowMotion && isActiveProcessing;
  const isBreathingAttr = allowMotion && isActiveProcessing;
  const isFloating =
    floating && allowMotion && !isError && !isPasswordHidden && !isActiveProcessing;

  const uid = useId().replace(/:/g, "");
  const eyeClipId = `${uid}-visor-clip`;
  const scanGradId = `${uid}-scan-grad`;
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [eyeOffset, setEyeOffset] = useState<{ x: number; y: number }>({
    x: 0,
    y: 0,
  });

  const shouldBlink =
    allowMotion &&
    !isPasswordHidden &&
    !isError &&
    !isSuccess &&
    !isRetrieving;
  const cursorTrackingAllowed =
    allowMotion && (isIdle || isWelcome);

  useEffect(() => {
    if (!cursorTrackingAllowed || typeof window === "undefined") {
      return;
    }

    const coarseMedia =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(pointer: coarse)")
        : null;
    const reducedMedia =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-reduced-motion: reduce)")
        : null;

    if (coarseMedia?.matches || reducedMedia?.matches) {
      return;
    }

    let rafId: number | null = null;
    let lastClientX = 0;
    let lastClientY = 0;

    const updateEyeOffset = () => {
      rafId = null;
      const el = rootRef.current;
      if (!el) {
        return;
      }
      const rect = el.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) {
        return;
      }
      const centerX = rect.left + rect.width / 2;
      const centerY = rect.top + rect.height / 2;
      const dx = lastClientX - centerX;
      const dy = lastClientY - centerY;
      const dist = Math.hypot(dx, dy);
      if (dist < 4) {
        setEyeOffset((prev) =>
          prev.x === 0 && prev.y === 0 ? prev : { x: 0, y: 0 }
        );
        return;
      }
      const scale = Math.min(1, dist / 220) * MAX_EYE_TRACK_PX;
      const nextX = Math.round((dx / dist) * scale * 10) / 10;
      const nextY = Math.round((dy / dist) * scale * 10) / 10;
      setEyeOffset((prev) =>
        prev.x === nextX && prev.y === nextY ? prev : { x: nextX, y: nextY }
      );
    };

    const handleMouseMove = (event: MouseEvent) => {
      if (coarseMedia?.matches || reducedMedia?.matches) {
        return;
      }
      lastClientX = event.clientX;
      lastClientY = event.clientY;
      if (rafId === null) {
        rafId = window.requestAnimationFrame(updateEyeOffset);
      }
    };

    const handleMouseLeave = () => {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
        rafId = null;
      }
      setEyeOffset((prev) =>
        prev.x === 0 && prev.y === 0 ? prev : { x: 0, y: 0 }
      );
    };

    const handlePreferenceChange = () => {
      if (coarseMedia?.matches || reducedMedia?.matches) {
        handleMouseLeave();
      }
    };

    window.addEventListener("mousemove", handleMouseMove, { passive: true });
    document.addEventListener("mouseleave", handleMouseLeave);
    window.addEventListener("blur", handleMouseLeave);
    coarseMedia?.addEventListener?.("change", handlePreferenceChange);
    reducedMedia?.addEventListener?.("change", handlePreferenceChange);

    return () => {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
      }
      window.removeEventListener("mousemove", handleMouseMove);
      document.removeEventListener("mouseleave", handleMouseLeave);
      window.removeEventListener("blur", handleMouseLeave);
      coarseMedia?.removeEventListener?.("change", handlePreferenceChange);
      reducedMedia?.removeEventListener?.("change", handlePreferenceChange);
    };
  }, [cursorTrackingAllowed]);

  const activeEyeOffset = cursorTrackingAllowed ? eyeOffset : { x: 0, y: 0 };
  const clampedGazeHint = Number.isFinite(gazeHint)
    ? Math.max(-1, Math.min(1, gazeHint))
    : 0;

  const eyePrimary = isError
    ? "#fbbf24"
    : isSuccess
      ? "#34d399"
      : isPasswordHidden
        ? "#94a3b8"
        : isThinkingState || isRetrieving || isReasoning
          ? "#67e8f9"
          : "#38bdf8";

  const eyeHighlight = isError
    ? "#fef3c7"
    : isSuccess
      ? "#d1fae5"
      : isPasswordHidden
        ? "#e2e8f0"
        : "#e0f2fe";

  const accentStroke = isError
    ? "#f59e0b"
    : isSuccess
      ? "#34d399"
      : isReasoning
        ? "#818cf8"
        : isThinkingState || isRetrieving || isGenerating
          ? "#22d3ee"
          : "#38bdf8";

  const eyeGroupTransform = !allowMotion
    ? undefined
    : isPasswordHidden
      ? "translate(0px, 2px) scaleY(0.28)"
      : isFocused
        ? "translate(3.5px, 1.5px)"
        : isTyping
          ? `translate(${(clampedGazeHint * 2.6).toFixed(2)}px, 1.6px)`
          : isCancelled
            ? "translate(0px, 0px)"
            : `translate(${activeEyeOffset.x}px, ${activeEyeOffset.y}px)`;

  const headTransform = !allowMotion
    ? undefined
    : isFocused
      ? "translate(2px, -1px) rotate(1.5deg)"
      : isPasswordHidden
        ? "translate(-1px, 2px) rotate(-1.5deg)"
        : isTyping
          ? `translate(0px, 1.5px) rotate(${(clampedGazeHint * 1.2).toFixed(2)}deg)`
          : isError
            ? "rotate(-2.2deg)"
            : isSuccess
              ? "translate(0px, -1.5px)"
              : "translate(0px, 0px)";

  const wrapperMotionClass = !allowMotion
    ? ""
    : isThinkingState
      ? "nexa-robot-thinking"
      : isRetrieving
        ? "nexa-robot-retrieving"
        : isReasoning
          ? "nexa-robot-reasoning"
          : isSuccess
            ? "nexa-mascot-happy"
            : isError
              ? "nexa-mascot-error-react"
              : isFloating
                ? "nexa-mascot-float"
                : "";

  const headAmbientClass = !allowMotion
    ? ""
    : isThinkingState
      ? "nexa-mascot-head-think"
      : isIdle
        ? "nexa-mascot-head-idle"
        : "";

  const eyeInnerMotionClass = !allowMotion
    ? ""
    : isRetrieving
      ? "nexa-mascot-eyes-scan"
      : isThinkingState || isReasoning
        ? "nexa-mascot-eyes-glow"
        : shouldBlink
          ? "nexa-mascot-eye-blink"
          : "";

  const leftArmMotionClass = !allowMotion
    ? ""
    : isGenerating
      ? "nexa-mascot-arm-gesture-left"
      : "";

  const rightArmMotionClass = !allowMotion
    ? ""
    : isWelcome
      ? "nexa-mascot-arm-wave"
      : isGenerating
        ? "nexa-mascot-arm-gesture-right"
        : isSuccess
          ? "nexa-mascot-arm-cheer"
          : "";

  const showAntennaPulse =
    allowMotion && (isThinkingState || isRetrieving || isReasoning);

  const wrapperSize = isAvatar
    ? "h-8 w-8 rounded-lg border border-[var(--nexa-border-strong)] bg-slate-900 dark:bg-[#0b1326] p-0.5 shadow-xs"
    : size === "compact" || size === "companion"
      ? "h-11 w-11"
      : "h-56 w-56 sm:h-64 sm:w-64";

  return (
    <div
      ref={rootRef}
      data-testid={`nexa-mascot-${size}`}
      data-mood={mood}
      data-thinking={isThinkingAttr ? "true" : "false"}
      data-breathing={isBreathingAttr ? "true" : "false"}
      data-floating={isFloating ? "true" : "false"}
      data-motion={allowMotion ? "enabled" : "static"}
      className={`relative inline-flex select-none items-center justify-center nexa-mascot-transition ${wrapperSize} ${wrapperMotionClass} ${className}`}
      aria-hidden="true"
    >
      <svg
        viewBox={isAvatar ? "38 14 184 146" : "24 14 212 246"}
        fill="none"
        className="relative h-full w-full overflow-visible"
      >
        <defs>
          <clipPath id={eyeClipId}>
            <rect x="68" y="54" width="124" height="80" rx="34" />
          </clipPath>
          <linearGradient id={scanGradId} x1="0%" y1="0%" x2="100%" y2="0%">
            <stop offset="0%" stopColor="#22d3ee" stopOpacity="0" />
            <stop offset="45%" stopColor="#22d3ee" stopOpacity="0.28" />
            <stop offset="50%" stopColor="#67e8f9" stopOpacity="0.7" />
            <stop offset="55%" stopColor="#22d3ee" stopOpacity="0.28" />
            <stop offset="100%" stopColor="#22d3ee" stopOpacity="0" />
          </linearGradient>
        </defs>

        {!isAvatar && (
          <>
            {/* Left arm / hand stabilizer */}
            <g
              className={`nexa-mascot-transition ${leftArmMotionClass}`}
              style={{
                transformBox: "view-box",
                transformOrigin: vbOrigin(64, 190),
              }}
            >
              <rect
                x="46"
                y="186"
                width="18"
                height="42"
                rx="8"
                fill="#111a30"
                stroke={isGenerating || isReasoning ? accentStroke : "#334155"}
                strokeWidth="1.5"
              />
              <line
                x1="51"
                y1="217"
                x2="59"
                y2="217"
                stroke={accentStroke}
                strokeOpacity={isGenerating || isReasoning ? "0.95" : "0.45"}
                strokeWidth="2"
                strokeLinecap="round"
              />
            </g>

            {/* Right arm / hand stabilizer (waves gently on Welcome, gestures during Generating) */}
            <g
              className={`nexa-mascot-transition ${rightArmMotionClass}`}
              style={{
                transformBox: "view-box",
                transformOrigin: vbOrigin(196, 190),
              }}
            >
              <rect
                x="196"
                y="186"
                width="18"
                height="42"
                rx="8"
                fill="#111a30"
                stroke={
                  isWelcome || isGenerating || isSuccess || isReasoning
                    ? accentStroke
                    : "#334155"
                }
                strokeWidth="1.5"
              />
              <line
                x1="201"
                y1="217"
                x2="209"
                y2="217"
                stroke={accentStroke}
                strokeOpacity={
                  isWelcome || isGenerating || isSuccess || isReasoning
                    ? "0.95"
                    : "0.45"
                }
                strokeWidth="2"
                strokeLinecap="round"
              />
            </g>

            {/* Flat geometric torso */}
            <path
              d="M 84 166 C 84 159, 91 154, 98 154 L 162 154 C 169 154, 176 159, 176 166 L 168 228 C 167 238, 159 245, 148 245 L 112 245 C 101 245, 93 238, 92 228 Z"
              fill="#111a30"
              stroke={isReasoning ? "#6366f1" : "#334155"}
              strokeWidth="1.6"
            />

            {/* Minimal geometric N-nexus hex badge */}
            <polygon
              points="130,178 146,187 146,205 130,214 114,205 114,187"
              fill="#070d1d"
              stroke={accentStroke}
              strokeOpacity={isReasoning || isSuccess ? "1" : "0.85"}
              strokeWidth="1.5"
            />
            <path
              d="M 123 201 L 123 189 L 137 201 L 137 189"
              stroke={isReasoning ? "#67e8f9" : accentStroke}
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

            {/* Internal reasoning energy conduit (visible ONLY during deterministic reasoning) */}
            {isReasoning && (
              <g data-testid="nexa-mascot-reasoning-circuit">
                <path
                  d="M 130 144 L 130 178"
                  stroke="#38bdf8"
                  strokeOpacity="0.4"
                  strokeWidth="4"
                  strokeLinecap="round"
                />
                <path
                  d="M 130 144 L 130 178"
                  stroke="#67e8f9"
                  strokeWidth="3.2"
                  strokeLinecap="round"
                  strokeDasharray="10 22"
                  className={allowMotion ? "nexa-mascot-circuit-flow" : undefined}
                />
                <path
                  d="M 114 196 L 86 206 L 64 206"
                  stroke="#818cf8"
                  strokeOpacity="0.45"
                  strokeWidth="3"
                  strokeLinecap="round"
                />
                <path
                  d="M 114 196 L 86 206 L 64 206"
                  stroke="#67e8f9"
                  strokeWidth="2.8"
                  strokeLinecap="round"
                  strokeDasharray="12 20"
                  className={allowMotion ? "nexa-mascot-circuit-flow" : undefined}
                />
                <path
                  d="M 146 196 L 174 206 L 196 206"
                  stroke="#818cf8"
                  strokeOpacity="0.45"
                  strokeWidth="3"
                  strokeLinecap="round"
                />
                <path
                  d="M 146 196 L 174 206 L 196 206"
                  stroke="#67e8f9"
                  strokeWidth="2.8"
                  strokeLinecap="round"
                  strokeDasharray="12 20"
                  className={allowMotion ? "nexa-mascot-circuit-flow" : undefined}
                />
                <polygon
                  points="130,178 146,187 146,205 130,214 114,205 114,187"
                  fill="none"
                  stroke="#67e8f9"
                  strokeWidth="3"
                  strokeDasharray="24 40"
                  className={allowMotion ? "nexa-mascot-circuit-flow" : undefined}
                />
              </g>
            )}
          </>
        )}

        {/* Head & Visor Outer Pose Group + Inner Ambient Motion Group */}
        <g
          className="nexa-mascot-transition"
          style={{
            transformBox: "view-box",
            transformOrigin: vbOrigin(130, 142),
            transform: headTransform,
          }}
        >
          <g
            className={headAmbientClass}
            style={{
              transformBox: "view-box",
              transformOrigin: vbOrigin(130, 142),
            }}
          >
            {/* Antenna */}
            <line
              x1="130"
              y1="29"
              x2="130"
              y2="44"
              stroke={
                isThinkingState || isRetrieving || isReasoning
                  ? "#38bdf8"
                  : "#475569"
              }
              strokeWidth="3"
              strokeLinecap="round"
            />
            {isReasoning && (
              <line
                x1="130"
                y1="27"
                x2="130"
                y2="44"
                stroke="#67e8f9"
                strokeWidth="3"
                strokeLinecap="round"
                strokeDasharray="8 16"
                className={allowMotion ? "nexa-mascot-circuit-flow" : undefined}
              />
            )}
            {showAntennaPulse && (
              <circle
                cx="130"
                cy="23"
                r="7.5"
                stroke={isReasoning ? "#818cf8" : "#22d3ee"}
                strokeWidth="1.6"
                className="nexa-mascot-antenna-ring"
                style={{
                  transformBox: "view-box",
                  transformOrigin: vbOrigin(130, 23),
                }}
              />
            )}
            <circle
              cx="130"
              cy="23"
              r="4.5"
              fill={
                isError
                  ? "#fbbf24"
                  : isSuccess
                    ? "#34d399"
                    : isThinkingState || isRetrieving || isReasoning
                      ? "#67e8f9"
                      : "#38bdf8"
              }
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
              stroke={
                isActiveProcessing || isSuccess ? accentStroke : "#334155"
              }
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
              stroke={isRetrieving ? "#22d3ee" : "#1e293b"}
              strokeWidth="1.4"
            />

            {/* Eyes & Optional Visor Scan Beam */}
            <g clipPath={`url(#${eyeClipId})`}>
              {isRetrieving && (
                <g data-testid="nexa-mascot-scan-beam">
                  <g className={allowMotion ? "nexa-mascot-scan-beam" : undefined}>
                    <rect
                      x="116"
                      y="54"
                      width="28"
                      height="80"
                      fill={`url(#${scanGradId})`}
                    />
                    <line
                      x1="130"
                      y1="56"
                      x2="130"
                      y2="132"
                      stroke="#a5f3fc"
                      strokeOpacity="0.65"
                      strokeWidth="1.6"
                    />
                  </g>
                </g>
              )}

              <g
                className="nexa-mascot-eye-transition"
                style={{
                  transformBox: "view-box",
                  transformOrigin: vbOrigin(130, 88),
                  transform: eyeGroupTransform,
                }}
              >
                <g
                  className={eyeInnerMotionClass || undefined}
                  style={{
                    transformBox: "view-box",
                    transformOrigin: vbOrigin(130, 88),
                  }}
                >
                  {isSuccess ? (
                    <>
                      {/* Happy curved eyes */}
                      <path
                        d="M 93 92 Q 104 77 115 92"
                        stroke={eyePrimary}
                        strokeWidth="4.2"
                        strokeLinecap="round"
                      />
                      <path
                        d="M 145 92 Q 156 77 167 92"
                        stroke={eyePrimary}
                        strokeWidth="4.2"
                        strokeLinecap="round"
                      />
                    </>
                  ) : isError ? (
                    <>
                      {/* Concerned slanted eyes */}
                      <rect
                        x="94"
                        y="76"
                        width="20"
                        height="24"
                        rx="8"
                        fill={eyePrimary}
                        transform="rotate(-8 104 88)"
                      />
                      <circle cx="101" cy="83" r="2.6" fill={eyeHighlight} />
                      <rect
                        x="146"
                        y="76"
                        width="20"
                        height="24"
                        rx="8"
                        fill={eyePrimary}
                        transform="rotate(8 156 88)"
                      />
                      <circle cx="153" cy="83" r="2.6" fill={eyeHighlight} />
                    </>
                  ) : (
                    <>
                      <rect
                        x="94"
                        y="74"
                        width="20"
                        height="28"
                        rx="9"
                        fill={eyePrimary}
                      />
                      {!isPasswordHidden && (
                        <circle cx="101" cy="82" r="3" fill={eyeHighlight} />
                      )}
                      <rect
                        x="146"
                        y="74"
                        width="20"
                        height="28"
                        rx="9"
                        fill={eyePrimary}
                      />
                      {!isPasswordHidden && (
                        <circle cx="153" cy="82" r="3" fill={eyeHighlight} />
                      )}
                    </>
                  )}
                </g>
              </g>
            </g>

            {/* Status expression line */}
            {isError ? (
              <path
                d="M 118 119 Q 130 113 142 119"
                stroke="#fbbf24"
                strokeWidth="2.2"
                strokeLinecap="round"
              />
            ) : isSuccess ? (
              <path
                d="M 115 113 Q 130 123 145 113"
                stroke="#34d399"
                strokeWidth="2.4"
                strokeLinecap="round"
              />
            ) : isPasswordHidden || isCancelled || isRetrieving || isReasoning ? (
              <path
                d="M 121 115 L 139 115"
                stroke={isPasswordHidden ? "#94a3b8" : accentStroke}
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
        </g>
      </svg>
    </div>
  );
}
