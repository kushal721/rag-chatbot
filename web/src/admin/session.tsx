/**
 * Admin sign-in. Signed out, the admin side is read-only: the real data when the API allows
 * public reads (ADR-0011), else sample data (ADR-0010). Signed in, edit controls work. The token from POST /admin/login lives in sessionStorage (gone when the tab
 * closes) and is dropped when it expires, read from its own `exp` claim.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { API_URL } from "../chat/api";

const KEY = "yrt.admin.token";
/** Where to go back to after signing in. */
export const RETURN_KEY = "yrt.admin.return";

export class LoginError extends Error {}

/** Seconds since the epoch at which the token expires, or null if it can't be read. */
export function tokenExpiry(token: string): number | null {
  const payload = token.split(".")[0];
  if (!payload) return null;
  try {
    const json = atob(payload.replace(/-/g, "+").replace(/_/g, "/"));
    const exp: unknown = (JSON.parse(json) as { exp?: unknown }).exp;
    return typeof exp === "number" ? exp : null;
  } catch {
    return null;
  }
}

function storedToken(now: number): string | null {
  const token = sessionStorage.getItem(KEY);
  if (!token) return null;
  const exp = tokenExpiry(token);
  if (exp === null || exp * 1000 <= now) {
    sessionStorage.removeItem(KEY);
    return null;
  }
  return token;
}

export function loginMessage(status: number, retryAfter: string | null): string {
  if (status === 401) return "Wrong password.";
  if (status === 429) {
    const minutes = Math.max(1, Math.ceil(Number(retryAfter ?? "60") / 60));
    return `Too many failed attempts. Try again in ${minutes} minute${minutes === 1 ? "" : "s"}.`;
  }
  if (status === 503) return "Admin isn't configured on the server (ADMIN_PASSWORD).";
  return "Sign-in failed. Please try again.";
}

export async function requestToken(password: string): Promise<string> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}/admin/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
  } catch {
    throw new LoginError("Can't reach the server. Is the API running?");
  }
  if (!response.ok) {
    throw new LoginError(loginMessage(response.status, response.headers.get("Retry-After")));
  }
  const { token } = (await response.json()) as { token: string };
  return token;
}

interface Session {
  signedIn: boolean;
  token: string | null;
  /** Read from the API: signed in, or signed out with ADMIN_PUBLIC_READ on (ADR-0011). */
  api: boolean;
  /** The API allows signed-out reads; null while that is being checked. */
  publicRead: boolean | null;
  signIn: (password: string) => Promise<void>;
  signOut: () => void;
}

const SessionContext = createContext<Session>({
  signedIn: false,
  token: null,
  api: false,
  publicRead: false,
  signIn: async () => {},
  signOut: () => {},
});

/** Whether the API answers admin reads without a token. Unreachable or older API: no. */
export async function checkPublicRead(): Promise<boolean> {
  try {
    const response = await fetch(`${API_URL}/admin/access`);
    if (!response.ok) return false;
    const body = (await response.json()) as { public_read?: unknown };
    return body.public_read === true;
  } catch {
    return false;
  }
}

export function AdminSessionProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(() => storedToken(Date.now()));
  const [publicRead, setPublicRead] = useState<boolean | null>(null);

  useEffect(() => {
    let live = true;
    void checkPublicRead().then((value) => live && setPublicRead(value));
    return () => {
      live = false;
    };
  }, []);

  const signOut = useCallback(() => {
    sessionStorage.removeItem(KEY);
    setToken(null);
  }, []);

  const signIn = useCallback(async (password: string) => {
    const fresh = await requestToken(password);
    sessionStorage.setItem(KEY, fresh);
    setToken(fresh);
  }, []);

  // Sign out when the token expires (the API would answer 401 from then on).
  useEffect(() => {
    const exp = token ? tokenExpiry(token) : null;
    if (exp === null) return;
    const timer = setTimeout(signOut, Math.max(0, exp * 1000 - Date.now()));
    return () => clearTimeout(timer);
  }, [token, signOut]);

  const value = useMemo(
    () => ({ signedIn: token !== null, token, api: token !== null || publicRead === true, publicRead, signIn, signOut }),
    [token, publicRead, signIn, signOut],
  );
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useAdminSession(): Session {
  return useContext(SessionContext);
}
