"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { subscribeSessionSync } from "@/lib/api";
import {
  fetchCurrentUser,
  loginAccount,
  logoutAllSessions,
  logoutCurrentSession,
  registerAccount,
  restoreAuthSession,
  updateCurrentUserProfile,
} from "@/lib/authApi";
import type {
  LoginRequest,
  RegisterRequest,
  UserProfile,
} from "@/types/auth";

export type AuthStatus = "loading" | "authenticated" | "unauthenticated";

export interface AuthContextValue {
  status: AuthStatus;
  user: UserProfile | null;
  login: (payload: LoginRequest) => Promise<UserProfile>;
  register: (payload: RegisterRequest) => Promise<UserProfile>;
  logout: () => Promise<void>;
  logoutAll: () => Promise<void>;
  refreshUser: () => Promise<UserProfile | null>;
  updateDisplayName: (displayName: string) => Promise<UserProfile>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<UserProfile | null>(null);

  useEffect(() => {
    const unsubscribe = subscribeSessionSync((session) => {
      if (session) {
        setUser(session.user);
        setStatus("authenticated");
      } else {
        setUser(null);
        setStatus("unauthenticated");
      }
    });

    let active = true;
    void restoreAuthSession().then((session) => {
      if (!active) {
        return;
      }
      if (session) {
        setUser(session.user);
        setStatus("authenticated");
      } else {
        setUser(null);
        setStatus("unauthenticated");
      }
    });

    return () => {
      active = false;
      unsubscribe();
    };
  }, []);

  const login = useCallback(async (payload: LoginRequest) => {
    const session = await loginAccount(payload);
    setUser(session.user);
    setStatus("authenticated");
    return session.user;
  }, []);

  const register = useCallback(async (payload: RegisterRequest) => {
    const session = await registerAccount(payload);
    setUser(session.user);
    setStatus("authenticated");
    return session.user;
  }, []);

  const logout = useCallback(async () => {
    try {
      await logoutCurrentSession();
    } catch {
      // In-memory state is always cleared by logoutCurrentSession's finally block.
    } finally {
      setUser(null);
      setStatus("unauthenticated");
    }
  }, []);

  const logoutAll = useCallback(async () => {
    try {
      await logoutAllSessions();
    } catch {
      // In-memory state is always cleared by logoutAllSessions's finally block.
    } finally {
      setUser(null);
      setStatus("unauthenticated");
    }
  }, []);

  const refreshUser = useCallback(async () => {
    try {
      const profile = await fetchCurrentUser();
      setUser(profile);
      setStatus("authenticated");
      return profile;
    } catch {
      return null;
    }
  }, []);

  const updateDisplayName = useCallback(async (displayName: string) => {
    const updated = await updateCurrentUserProfile({
      display_name: displayName,
    });
    setUser(updated);
    return updated;
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      user,
      login,
      register,
      logout,
      logoutAll,
      refreshUser,
      updateDisplayName,
    }),
    [
      status,
      user,
      login,
      register,
      logout,
      logoutAll,
      refreshUser,
      updateDisplayName,
    ]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within an AuthProvider.");
  }
  return ctx;
}
