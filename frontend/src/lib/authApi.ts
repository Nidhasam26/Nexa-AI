import {
  apiRequest,
  applyAuthSession,
  readCsrfToken,
  refreshSessionSingleFlight,
} from "@/lib/api";
import type {
  AuthTokenResponse,
  LoginRequest,
  LogoutResponse,
  RegisterRequest,
  UpdateProfileRequest,
  UserProfile,
} from "@/types/auth";

export async function registerAccount(
  payload: RegisterRequest
): Promise<AuthTokenResponse> {
  const session = await apiRequest<AuthTokenResponse>("/api/v1/auth/register", {
    method: "POST",
    body: payload,
    includeCredentials: true,
  });
  applyAuthSession(session);
  return session;
}

export async function loginAccount(
  payload: LoginRequest
): Promise<AuthTokenResponse> {
  const session = await apiRequest<AuthTokenResponse>("/api/v1/auth/login", {
    method: "POST",
    body: payload,
    includeCredentials: true,
  });
  applyAuthSession(session);
  return session;
}

export function restoreAuthSession(): Promise<AuthTokenResponse | null> {
  return refreshSessionSingleFlight();
}

export async function logoutCurrentSession(): Promise<LogoutResponse> {
  const csrfToken = readCsrfToken();
  try {
    if (!csrfToken) {
      return { status: "logged_out", revoked_sessions: 0 };
    }
    return await apiRequest<LogoutResponse>("/api/v1/auth/logout", {
      method: "POST",
      csrf: true,
      includeCredentials: true,
      retryOnUnauthorized: false,
    });
  } finally {
    applyAuthSession(null);
  }
}

export async function logoutAllSessions(): Promise<LogoutResponse> {
  try {
    return await apiRequest<LogoutResponse>("/api/v1/auth/logout-all", {
      method: "POST",
      auth: true,
      includeCredentials: true,
    });
  } finally {
    applyAuthSession(null);
  }
}

export function fetchCurrentUser(): Promise<UserProfile> {
  return apiRequest<UserProfile>("/api/v1/users/me", {
    method: "GET",
    auth: true,
  });
}

export function updateCurrentUserProfile(
  payload: UpdateProfileRequest
): Promise<UserProfile> {
  return apiRequest<UserProfile>("/api/v1/users/me", {
    method: "PATCH",
    body: payload,
    auth: true,
  });
}
