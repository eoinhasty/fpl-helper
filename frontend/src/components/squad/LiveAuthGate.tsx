import React, { useState } from "react";
import {
  ArrowRightStartOnRectangleIcon,
  CodeBracketIcon,
  LockClosedIcon,
  ShieldCheckIcon,
} from "@heroicons/react/20/solid";
import Card from "../ui/Card";
import { ApiError, fplLogin, isAuthenticated } from "../../lib/api";

const CONSENT_KEY = "fpl_consent_v1";

function hasConsented(): boolean {
  try {
    return localStorage.getItem(CONSENT_KEY) === "1";
  } catch {
    return false;
  }
}

type Props = {
  children: React.ReactNode;
  onAuthenticated: () => void;
};

export default function LiveAuthGate({ children, onAuthenticated }: Props) {
  const [authed, setAuthed] = useState(isAuthenticated);
  const [consented, setConsented] = useState(hasConsented);

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (authed) return <>{children}</>;

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      await fplLogin(email.trim(), password);
      setAuthed(true);
      onAuthenticated();
    } catch (err: unknown) {
      const status = err instanceof ApiError ? err.status : null;
      if (status === 401) {
        setError("Incorrect email or password.");
      } else if (status === 429) {
        setError("Too many sign-in attempts — wait a minute and try again.");
      } else {
        setError("Could not connect to FPL. Please try again.");
      }
    } finally {
      setLoading(false);
    }
  }

  function onConsent(checked: boolean) {
    setConsented(checked);
    if (checked) {
      try {
        localStorage.setItem(CONSENT_KEY, "1");
      } catch {
        // localStorage throws in some private browsing contexts
      }
    }
  }

  return (
    <div className="flex items-start justify-center px-4 pt-10 lg:pt-16">
      <Card className="w-full max-w-md overflow-hidden">
        <div className="p-6 pb-5">
          <div className="mb-5 flex items-start gap-3">
            <div className="grid h-10 w-10 shrink-0 place-content-center rounded-xl bg-primary/10 text-primary-strong">
              <LockClosedIcon className="h-5 w-5" aria-hidden="true" />
            </div>
            <div>
              <h2 className="text-lg leading-tight font-semibold text-foreground">Sign in with your FPL account</h2>
              <p className="mt-1 text-sm leading-snug text-muted-foreground">
                Live shows your actual team with points as they happen. Squad view works without signing in.
              </p>
            </div>
          </div>

          <form onSubmit={onSubmit} className="flex flex-col gap-3">
            <div>
              <label className="mb-1 block text-sm font-medium text-foreground" htmlFor="fpl-email">
                FPL email
              </label>
              <input
                id="fpl-email"
                className="input py-2"
                type="email"
                autoComplete="email"
                placeholder="you@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                disabled={loading}
              />
            </div>

            <div>
              <label className="mb-1 block text-sm font-medium text-foreground" htmlFor="fpl-password">
                FPL password
              </label>
              <input
                id="fpl-password"
                className="input py-2"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                disabled={loading}
              />
            </div>

            {!consented && (
              <label className="flex cursor-pointer items-start gap-2 text-sm text-foreground select-none">
                <input
                  type="checkbox"
                  className="mt-0.5 rounded border-border"
                  checked={consented}
                  onChange={(e) => onConsent(e.target.checked)}
                />
                <span>I understand how my sign-in is handled (below)</span>
              </label>
            )}

            {error && <p className="text-sm text-destructive">{error}</p>}

            <button
              className="btn btn-primary mt-1 w-full cursor-pointer py-2"
              type="submit"
              disabled={loading || !consented}
            >
              {loading ? "Signing in…" : "Sign in"}
            </button>
          </form>
        </div>

        {/* Always shown, not just before consent: a third-party site asking
            for a real password should explain itself every time */}
        <div className="border-t border-border bg-muted/40 px-6 py-4">
          <p className="mb-2 text-xs font-medium text-foreground">How your sign-in is handled</p>
          <ul className="space-y-2 text-xs leading-relaxed text-muted-foreground">
            <TrustPoint Icon={ShieldCheckIcon}>
              Your email and password go over HTTPS to this site's server, which signs in to Fantasy Premier League for
              you. They're used once and never stored or logged.
            </TrustPoint>
            <TrustPoint Icon={ArrowRightStartOnRectangleIcon}>
              Only the session FPL returns is kept, in this browser. Disconnect in Settings at any time — that ends the
              session at FPL too.
            </TrustPoint>
            <TrustPoint Icon={CodeBracketIcon}>
              The sign-in code is open source:{" "}
              <a
                href="https://github.com/eoinhasty/fpl-helper/blob/main/backend/app/api/auth.py"
                target="_blank"
                rel="noopener noreferrer"
                className="rounded underline hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              >
                read it on GitHub
              </a>
              . More in the{" "}
              <a
                href="/privacy"
                target="_blank"
                rel="noopener noreferrer"
                className="rounded underline hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              >
                privacy policy
              </a>
              .
            </TrustPoint>
          </ul>
        </div>
      </Card>
    </div>
  );
}

function TrustPoint({ Icon, children }: { Icon: typeof LockClosedIcon; children: React.ReactNode }) {
  return (
    <li className="flex items-start gap-2">
      <Icon className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span>{children}</span>
    </li>
  );
}
