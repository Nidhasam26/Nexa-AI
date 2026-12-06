"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { AuthForm } from "@/components/auth/AuthForm";
import { useAuth } from "@/context/AuthProvider";

export default function LoginPage() {
  const router = useRouter();
  const { status } = useAuth();

  useEffect(() => {
    if (status === "authenticated") {
      router.replace("/chat");
    }
  }, [status, router]);

  return (
    <div className="flex min-h-[calc(100dvh-10rem)] flex-col items-center justify-center py-6">
      <h1 className="sr-only">Nexa-AI Authentication</h1>
      <AuthForm onSuccess={() => router.replace("/chat")} />
    </div>
  );
}
