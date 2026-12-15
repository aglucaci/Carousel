"use client";

import { createContext, useCallback, useContext, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { ApiError, SIGNED_OUT, client, type Me } from "@/lib/api";
import { Button, ErrorNote, Loading, PageHeader } from "./ui";

type Session = { me?: Me; signedOut: boolean; ready: boolean; refresh: () => Promise<void> };
const Context = createContext<Session>({ signedOut: false, ready: true, refresh: async () => {} });

/** The signed-in user; undefined while loading, signed out, or when the API can't be reached. */
export const useMe = () => useContext(Context).me;

export function SessionProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<Omit<Session, "refresh">>({ signedOut: false, ready: false });
  const refresh = useCallback(async () => {
    try {
      setState({ me: await client.me(), signedOut: false, ready: true });
    } catch (e) {
      // Anything but "sign in" (the API being down, say) is left to the page to report.
      setState({ signedOut: e instanceof ApiError && e.status === 401, ready: true });
    }
  }, []);
  useEffect(() => {
    void refresh();
    const ended = () => setState({ signedOut: true, ready: true });
    window.addEventListener(SIGNED_OUT, ended);
    return () => window.removeEventListener(SIGNED_OUT, ended);
  }, [refresh]);
  return <Context.Provider value={{ ...state, refresh }}>{children}</Context.Provider>;
}

/** The page, or the sign-in form when this server has users and nobody is signed in. */
export function SignInGate({ children }: { children: ReactNode }) {
  const { ready, signedOut, refresh } = useContext(Context);
  const [token, setToken] = useState("");
  const [error, setError] = useState<Error | undefined>();
  const [busy, setBusy] = useState(false);
  if (!ready) return <Loading />;
  if (!signedOut) return children;

  async function signIn(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      await client.signIn(token.trim());
      setToken("");
      await refresh();
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader title="Sign in" subtitle="This server has several users. Ask its admin for your token." />
      <form onSubmit={signIn} className="flex max-w-md flex-wrap items-end gap-2 text-sm">
        <label className="min-w-0 flex-1">
          <span className="mb-1 block text-muted">Your token</span>
          <input
            type="password"
            required
            autoComplete="current-password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            className="w-full rounded-md border border-border bg-surface px-3 py-1.5"
          />
        </label>
        <Button type="submit" variant="primary" disabled={busy}>
          Sign in
        </Button>
      </form>
      <ErrorNote error={error} />
    </>
  );
}

export function SignedInAs() {
  const { me } = useContext(Context);
  if (!me?.multi_user) return null;
  return (
    <span className="ml-auto flex items-center gap-2 text-sm text-muted">
      {me.name}
      <Button
        variant="ghost"
        onClick={async () => {
          await client.signOut();
          window.location.assign("/"); // a full load, so nothing of this user stays on the page
        }}
      >
        Sign out
      </Button>
    </span>
  );
}
