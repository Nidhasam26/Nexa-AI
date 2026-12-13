"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { useAuth } from "@/context/AuthProvider";

const NAV_LINKS = [
  { href: "/", label: "Overview" },
  { href: "/chat", label: "Chat Workspace" },
  { href: "/admin", label: "Admin Dashboard" },
] as const;

export function AppHeader() {
  const pathname = usePathname();
  const router = useRouter();
  const { status, user, logout, logoutAll } = useAuth();
  const [menuOpen, setMenuOpen] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!menuOpen) {
      return;
    }
    const handleClickOutside = (event: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", handleClickOutside);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [menuOpen]);

  const handleLogout = async (allDevices: boolean) => {
    setSigningOut(true);
    setMenuOpen(false);
    try {
      if (allDevices) {
        await logoutAll();
      } else {
        await logout();
      }
      if (pathname.startsWith("/chat")) {
        router.replace("/login");
      }
    } finally {
      setSigningOut(false);
    }
  };

  const userInitial =
    user?.display_name?.trim().charAt(0).toUpperCase() ||
    user?.email?.charAt(0).toUpperCase() ||
    "U";

  return (
    <header className="sticky top-0 z-30 h-14 shrink-0 border-b border-slate-800/80 bg-slate-950/90 backdrop-blur-md">
      <div className="mx-auto flex h-full max-w-[1600px] items-center justify-between gap-2 px-3 sm:gap-3 sm:px-6">
        <div className="flex min-w-0 flex-1 items-center gap-2 sm:gap-5">
          <Link href="/" className="flex shrink-0 items-center gap-2">
            <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-sky-500/15 font-mono text-sm font-bold text-sky-400 ring-1 ring-sky-500/30">
              N
            </span>
            <span className="hidden text-base font-semibold tracking-tight text-slate-100 sm:inline">
              Nexa-AI
            </span>
          </Link>

          <nav
            aria-label="Primary navigation"
            className="nexa-scroll flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto sm:gap-2"
          >
            {NAV_LINKS.map((item) => {
              const isActive =
                item.href === "/"
                  ? pathname === "/"
                  : pathname.startsWith(item.href);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={
                    isActive
                      ? "whitespace-nowrap rounded-lg bg-slate-800/90 px-1.5 py-1.5 text-[11px] font-medium text-white sm:px-3 sm:text-sm"
                      : "whitespace-nowrap rounded-lg px-1.5 py-1.5 text-[11px] font-medium text-slate-400 transition hover:bg-slate-900 hover:text-slate-100 sm:px-3 sm:text-sm"
                  }
                >
                  {item.label}
                </Link>
              );
            })}
          </nav>
        </div>

        <div className="flex shrink-0 items-center gap-1.5 sm:gap-2">
          {status === "loading" && (
            <span className="h-7 w-20 animate-pulse rounded-lg bg-slate-800/70" />
          )}

          {status === "unauthenticated" && (
            <Link
              href="/login"
              className="rounded-lg border border-sky-500/40 bg-sky-500/10 px-3 py-1.5 text-xs font-semibold text-sky-300 transition hover:bg-sky-500/20 sm:text-sm"
            >
              Sign in
            </Link>
          )}

          {status === "authenticated" && user && (
            <div ref={menuRef} className="relative">
              <button
                type="button"
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                onClick={() => setMenuOpen((prev) => !prev)}
                disabled={signingOut}
                className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-900/90 px-2.5 py-1.5 text-sm text-slate-200 transition hover:border-slate-700 hover:bg-slate-800"
              >
                <span className="inline-flex h-6 w-6 items-center justify-center rounded-full bg-sky-500/20 text-xs font-semibold text-sky-300">
                  {userInitial}
                </span>
                <span className="hidden max-w-[140px] truncate text-xs font-medium sm:inline">
                  {user.display_name}
                </span>
                <svg
                  className="h-3.5 w-3.5 text-slate-400"
                  viewBox="0 0 20 20"
                  fill="currentColor"
                  aria-hidden="true"
                >
                  <path
                    fillRule="evenodd"
                    d="M5.23 7.21a.75.75 0 011.06.02L10 11.168l3.71-3.938a.75.75 0 111.08 1.04l-4.25 4.5a.75.75 0 01-1.08 0l-4.25-4.5a.75.75 0 01.02-1.06z"
                    clipRule="evenodd"
                  />
                </svg>
              </button>

              {menuOpen && (
                <div
                  role="menu"
                  className="absolute right-0 mt-2 w-60 rounded-xl border border-slate-800 bg-slate-900 p-1.5 shadow-2xl shadow-black/60"
                >
                  <div className="border-b border-slate-800 px-3 py-2">
                    <p className="truncate text-sm font-medium text-slate-100">
                      {user.display_name}
                    </p>
                    <p className="truncate text-xs text-slate-400">
                      {user.email}
                    </p>
                  </div>
                  <div className="py-1">
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => void handleLogout(false)}
                      className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs font-medium text-slate-200 transition hover:bg-slate-800"
                    >
                      <span>Sign out</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => void handleLogout(true)}
                      className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs font-medium text-rose-300 transition hover:bg-rose-950/50"
                    >
                      <span>Sign out all devices</span>
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
