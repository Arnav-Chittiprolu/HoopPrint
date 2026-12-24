"use client";

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { createClient } from "@/lib/supabase/client";
import { formatAuthError } from "@/lib/auth-errors";
import { BrandMark } from "@/components/app-header";

const fieldClass =
  "rounded-lg border border-zinc-200 bg-white px-3 py-2.5 outline-none ring-orange-600 transition-shadow duration-200 focus:ring-2";

type LinkState = "checking" | "ready" | "invalid";

/** Landing page for the emailed reset link; also works for anyone already signed in. */
export default function ResetPasswordPage() {
  const router = useRouter();
  const [linkState, setLinkState] = useState<LinkState>("checking");
  const [email, setEmail] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        // The client swaps the link's ?code= for a session while it starts up, and
        // getSession waits for that. No session means a bad, used or expired link.
        const { data } = await createClient().auth.getSession();
        if (cancelled) return;
        setEmail(data.session?.user.email ?? null);
        setLinkState(data.session ? "ready" : "invalid");
      } catch {
        if (!cancelled) setLinkState("invalid");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (password !== confirm) {
      setError("Those passwords don’t match.");
      return;
    }
    setLoading(true);
    try {
      const { error: updateError } = await createClient().auth.updateUser({ password });
      if (updateError) {
        setError(formatAuthError(updateError.message));
        return;
      }
      router.push("/dashboard");
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not change your password");
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="relative flex min-h-full flex-1 flex-col">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_at_top,_#fff7ed_0%,_#fafafa_55%)]"
      />
      <div className="relative z-10 mx-auto flex w-full max-w-md flex-1 flex-col justify-center px-6 py-16">
        <BrandMark />
        <h1 className="mt-8 text-3xl font-semibold tracking-tight text-zinc-900">
          Choose a new password
        </h1>

        {linkState === "checking" ? (
          <p className="mt-2 text-sm text-zinc-600">Checking your link…</p>
        ) : null}

        {linkState === "invalid" ? (
          <p className="mt-2 text-sm text-zinc-600" role="alert">
            This reset link has expired, was already used, or was opened in a different browser.{" "}
            <Link href="/forgot-password" className="font-medium text-orange-700 hover:underline">
              Send a new one
            </Link>
          </p>
        ) : null}

        {linkState === "ready" ? (
          <>
            {email ? <p className="mt-2 text-sm text-zinc-600">For {email}</p> : null}
            <form onSubmit={onSubmit} className="hp-card mt-8 flex flex-col gap-4 p-5">
              <label className="flex flex-col gap-1 text-sm">
                <span className="font-medium text-zinc-800">New password</span>
                <input
                  type="password"
                  required
                  minLength={6}
                  autoComplete="new-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className={fieldClass}
                />
              </label>
              <label className="flex flex-col gap-1 text-sm">
                <span className="font-medium text-zinc-800">Type it again</span>
                <input
                  type="password"
                  required
                  minLength={6}
                  autoComplete="new-password"
                  value={confirm}
                  onChange={(e) => setConfirm(e.target.value)}
                  className={fieldClass}
                />
              </label>
              {error ? (
                <p className="text-sm text-red-600" role="alert">
                  {error}
                </p>
              ) : null}
              <button
                type="submit"
                disabled={loading}
                className="rounded-lg bg-zinc-900 px-4 py-2.5 text-sm font-medium text-white transition-colors duration-200 hover:bg-zinc-800 disabled:opacity-60"
              >
                {loading ? "Saving…" : "Save password"}
              </button>
            </form>
          </>
        ) : null}
      </div>
    </main>
  );
}
