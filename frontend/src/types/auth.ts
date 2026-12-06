export type UserRole = "user" | "admin";
export type UserStatus = "active" | "suspended" | "deleted";

export interface UserProfile {
  id: string;
  email: string;
  display_name: string;
  role: UserRole;
  status: UserStatus;
  created_at: string;
  updated_at: string;
}

export interface AuthTokenResponse {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  user: UserProfile;
}

export interface LogoutResponse {
  status: "logged_out";
  revoked_sessions: number;
}

export interface RegisterRequest {
  email: string;
  display_name: string;
  password: string;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface UpdateProfileRequest {
  display_name: string;
}
