"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import {
  IconChat,
  NexaMark,
} from "@/components/ui/NexaIcons";
import { useAuth } from "@/context/AuthProvider";

const PRIMARY_NAV_LINKS = [
  { href: "/chat", label: "Chat", Icon: IconChat },
] as const;

export function AppHeader() {
  const pathname = usePathname();
  const router = useRouter();
  const { status, user, logout, logoutAll } = useAuth();
  const [menuOpen, setMenuOpen] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  const visibleNavLinks = PRIMARY_NAV_LINKS;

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
      if (
        pathname.startsWith("/chat") ||
        pathname.startsWith("/knowledge") ||
        pathname.startsWith("/rules") ||
        pathname.startsWith("/activity") ||
        pathname.startsWith("/account")
      ) {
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
    <header className="sticky top-0 z-30 h-14 shrink-0 border-b border-slate-400/[0.14] bg-[#060a16]/92 backdrop-blur-md">
      <div className="mx-auto flex h-full max-w-[1600px] items-center justify-between gap-2 px-3 sm:gap-4 sm:px-6">
        <div className="flex min-w-0 flex-1 items-center gap-2 sm:gap-5">
          <Link
            href={status === "authenticated" ? "/chat" : "/"}
            className="group flex shrink-0 items-center gap-2.5"
          >
            <NexaMark className="h-7 w-7 transition-transform group-hover:scale-[1.03]" />
            <div className="hidden items-baseline gap-1.5 sm:flex">
              <span className="text-[15px] font-bold tracking-tight text-white">
                NEXA<span className="text-cyan-300">-AI</span>
              </span>
              <span className="rounded border border-cyan-400/25 bg-cyan-400/10 px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-widest text-cyan-200">
                Assistant
              </span>
            </div>
          </Link>

          <nav
            aria-label="Primary navigation"
            className="nexa-scroll flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto sm:gap-1"
          >
            {visibleNavLinks.map((item) => {
              const isActive = pathname.startsWith(item.href);
              const Icon = item.Icon;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={
                    isActive
                      ? "inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg border border-cyan-400/25 bg-blue-500/15 px-2 py-1.5 text-[11px] font-medium text-white shadow-xs sm:px-3 sm:text-[13px]"
                      : "inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg border border-transparent px-2 py-1.5 text-[11px] font-medium text-slate-400 transition hover:bg-slate-800/60 hover:text-slate-100 sm:px-3 sm:text-[13px]"
                  }
                >
                  <Icon
                    className={`hidden h-3.5 w-3.5 sm:block ${
                      isActive ? "text-cyan-300" : "text-slate-500"
                    }`}
                  />
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </nav>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {status === "loading" && (
            <span className="h-7 w-20 animate-pulse rounded-lg bg-slate-800/70" />
          )}

          {status === "unauthenticated" && (
            <Link
              href="/login"
              className="nexa-btn-primary rounded-lg px-3 py-1.5 text-xs sm:text-[13px]"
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
                data-testid="profile-menu-button"
                onClick={() => setMenuOpen((prev) => !prev)}
                disabled={signingOut}
                className="flex items-center gap-2 rounded-lg border border-slate-400/20 bg-slate-900/70 px-2 py-1.5 text-sm text-slate-200 transition hover:border-cyan-400/40 hover:bg-slate-800/80"
              >
                <span className="inline-flex h-6 w-6 items-center justify-center rounded-md bg-cyan-400/15 font-mono text-xs font-semibold text-cyan-300 ring-1 ring-cyan-400/35">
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
                  data-testid="profile-menu-dropdown"
                  className="nexa-panel absolute right-0 mt-2 w-60 rounded-xl p-1.5"
                >
                  <div className="border-b border-slate-700/60 px-3 py-2">
                    <p className="truncate text-sm font-medium text-white">
                      {user.display_name}
                    </p>
                    <p className="truncate text-xs text-slate-400">
                      {user.email}
                    </p>
                    <p className="mt-0.5 font-mono text-[10px] uppercase tracking-wider text-cyan-300">
                      {user.role}
                    </p>
                  </div>
                  <div className="py-1">
                    <Link
                      href="/account"
                      role="menuitem"
                      data-testid="menu-account-settings"
                      onClick={() => setMenuOpen(false)}
                      className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs font-medium text-slate-200 transition hover:bg-slate-800/80"
                    >
                      <span>Account &amp; Settings</span>
                    </Link>
                    {user.role === "admin" && (
                      <Link
                        href="/admin"
                        role="menuitem"
                        data-testid="menu-admin-panel"
                        onClick={() => setMenuOpen(false)}
                        className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs font-medium text-amber-200 transition hover:bg-slate-800/80"
                      >
                        <span>Admin Panel</span>
                      </Link>
                    )}
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => void handleLogout(false)}
                      className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs font-medium text-slate-200 transition hover:bg-slate-800/80"
                    >
                      <span>Sign out</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => void handleLogout(true)}
                      className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs font-medium text-rose-300 transition hover:bg-rose-500/10"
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
