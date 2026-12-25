"use client";

import { useEffect, useState } from "react";
import { AuthExperience } from "@/components/auth/AuthExperience";
import type { AuthFormMode } from "@/components/auth/AuthForm";

export default function LoginPage() {
  const [initialMode, setInitialMode] = useState<AuthFormMode>("login");

  useEffect(() => {
    if (typeof window !== "undefined") {
      const params = new URLSearchParams(window.location.search);
      if (params.get("mode") === "register") {
        setInitialMode("register");
      }
    }
  }, []);

  return <AuthExperience key={initialMode} initialMode={initialMode} />;
}
