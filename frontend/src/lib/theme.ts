export type ThemePreference = "dark" | "light" | "system";
export type ResolvedTheme = "dark" | "light";

export const THEME_COOKIE_NAME = "nexa_theme";
export const DEFAULT_THEME_PREFERENCE: ThemePreference = "system";

export function parseThemePreference(raw: unknown): ThemePreference {
  if (typeof raw !== "string") {
    return DEFAULT_THEME_PREFERENCE;
  }
  const normalized = raw.trim().toLowerCase();
  if (normalized === "dark" || normalized === "light" || normalized === "system") {
    return normalized;
  }
  return DEFAULT_THEME_PREFERENCE;
}

export function resolveTheme(
  preference: ThemePreference,
  systemPrefersDark: boolean
): ResolvedTheme {
  if (preference === "dark") {
    return "dark";
  }
  if (preference === "light") {
    return "light";
  }
  return systemPrefersDark ? "dark" : "light";
}

export function readThemeCookie(cookieString: string | null | undefined): ThemePreference {
  if (!cookieString) {
    return DEFAULT_THEME_PREFERENCE;
  }
  const parts = cookieString.split(";");
  for (const part of parts) {
    const trimmed = part.trim();
    if (trimmed.startsWith(`${THEME_COOKIE_NAME}=`)) {
      const value = trimmed.slice(THEME_COOKIE_NAME.length + 1);
      try {
        return parseThemePreference(decodeURIComponent(value));
      } catch {
        return DEFAULT_THEME_PREFERENCE;
      }
    }
  }
  return DEFAULT_THEME_PREFERENCE;
}

export function buildThemeCookieString(
  preference: ThemePreference,
  isHttps: boolean = false
): string {
  const safePref = parseThemePreference(preference);
  const base = `${THEME_COOKIE_NAME}=${encodeURIComponent(safePref)}; Path=/; Max-Age=31536000; SameSite=Lax`;
  return isHttps ? `${base}; Secure` : base;
}

export function applyThemeToDocument(
  root: HTMLElement,
  preference: ThemePreference,
  systemPrefersDark: boolean
): ResolvedTheme {
  const resolved = resolveTheme(preference, systemPrefersDark);
  root.dataset.themePreference = preference;
  root.dataset.theme = resolved;
  root.classList.toggle("dark", resolved === "dark");
  root.classList.toggle("light", resolved === "light");
  root.style.colorScheme = resolved;
  return resolved;
}

/**
 * Executed synchronously before first paint with a per-request CSP nonce.
 * Reads only the `nexa_theme` preference cookie (never touches localStorage
 * so auth browser-storage security invariants remain strictly empty).
 */
export const THEME_INIT_SCRIPT = `(function(){try{var p='system',c=document.cookie?document.cookie.split(';'):[];for(var i=0;i<c.length;i++){var t=c[i].trim();if(t.indexOf('nexa_theme=')===0){var v=decodeURIComponent(t.slice(11)).toLowerCase();if(v==='dark'||v==='light'||v==='system'){p=v;}break;}}var m=window.matchMedia&&window.matchMedia('(prefers-color-scheme: dark)').matches;var r=p==='dark'?'dark':(p==='light'?'light':(m?'dark':'light'));var e=document.documentElement;e.dataset.themePreference=p;e.dataset.theme=r;e.classList.toggle('dark',r==='dark');e.classList.toggle('light',r==='light');e.style.colorScheme=r;}catch(_){}})();`;
