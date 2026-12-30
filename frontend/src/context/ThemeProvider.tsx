"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import {
  applyThemeToDocument,
  buildThemeCookieString,
  DEFAULT_THEME_PREFERENCE,
  parseThemePreference,
  readThemeCookie,
  resolveTheme,
  type ResolvedTheme,
  type ThemePreference,
} from "@/lib/theme";

interface ThemeContextValue {
  theme: ThemePreference;
  resolvedTheme: ResolvedTheme;
  setTheme: (next: ThemePreference) => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

function getSystemPrefersDark(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return true;
  }
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

export function ThemeProvider({
  initialPreference = DEFAULT_THEME_PREFERENCE,
  children,
}: {
  initialPreference?: ThemePreference;
  children: React.ReactNode;
}) {
  const [theme, setThemeState] = useState<ThemePreference>(() =>
    parseThemePreference(initialPreference)
  );
  // Match SSR default during initial hydration, then sync actual OS preference on mount.
  const [systemPrefersDark, setSystemPrefersDark] = useState<boolean>(true);

  // Sync cookie/init-script preference and OS prefers-color-scheme on mount & updates.
  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }

    const cookiePref = readThemeCookie(document.cookie);
    const domPref = parseThemePreference(
      document.documentElement.dataset.themePreference ?? cookiePref
    );
    const effectivePref =
      document.cookie.includes("nexa_theme=") ? cookiePref : domPref;
    setThemeState(effectivePref);

    const media =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-color-scheme: dark)")
        : null;

    const currentSysDark = media ? media.matches : true;
    setSystemPrefersDark(currentSysDark);
    applyThemeToDocument(document.documentElement, effectivePref, currentSysDark);

    const handleMediaChange = (event: MediaQueryListEvent) => {
      setSystemPrefersDark(event.matches);
    };

    media?.addEventListener?.("change", handleMediaChange);

    let channel: BroadcastChannel | null = null;
    try {
      if (typeof BroadcastChannel !== "undefined") {
        channel = new BroadcastChannel("nexa-theme-sync");
        channel.onmessage = (event) => {
          const synced = parseThemePreference(event.data);
          setThemeState(synced);
        };
      }
    } catch {
      // BroadcastChannel may be blocked in restricted contexts; focus listener handles sync.
    }

    const handleFocusSync = () => {
      const latest = readThemeCookie(document.cookie);
      setThemeState(latest);
    };
    window.addEventListener("focus", handleFocusSync);

    return () => {
      media?.removeEventListener?.("change", handleMediaChange);
      window.removeEventListener("focus", handleFocusSync);
      channel?.close();
    };
  }, []);

  // Keep DOM attributes/classes synchronized with theme and OS color-scheme state.
  useEffect(() => {
    if (typeof document === "undefined") {
      return;
    }
    applyThemeToDocument(document.documentElement, theme, systemPrefersDark);
  }, [theme, systemPrefersDark]);

  const setTheme = useCallback((next: ThemePreference) => {
    const safeNext = parseThemePreference(next);
    setThemeState(safeNext);

    if (typeof document !== "undefined") {
      const isHttps =
        typeof window !== "undefined" && window.location.protocol === "https:";
      document.cookie = buildThemeCookieString(safeNext, isHttps);
      applyThemeToDocument(
        document.documentElement,
        safeNext,
        getSystemPrefersDark()
      );
    }

    try {
      if (typeof BroadcastChannel !== "undefined") {
        const channel = new BroadcastChannel("nexa-theme-sync");
        channel.postMessage(safeNext);
        channel.close();
      }
    } catch {
      // Non-fatal in environments without BroadcastChannel.
    }
  }, []);

  const resolvedTheme = useMemo(
    () => resolveTheme(theme, systemPrefersDark),
    [theme, systemPrefersDark]
  );

  const value = useMemo<ThemeContextValue>(
    () => ({
      theme,
      resolvedTheme,
      setTheme,
    }),
    [theme, resolvedTheme, setTheme]
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (!ctx) {
    throw new Error("useTheme must be used within a ThemeProvider");
  }
  return ctx;
}
