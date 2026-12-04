import { useState, type FormEvent } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link, useRouter } from "../../router";
import { LoginError, RETURN_KEY, useAdminSession } from "../session";

export function Login() {
  usePageTitle("Sign in · Admin");
  const { signIn, signedIn } = useAdminSession();
  const { navigate } = useRouter();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await signIn(password);
      const back = sessionStorage.getItem(RETURN_KEY);
      sessionStorage.removeItem(RETURN_KEY);
      navigate(back?.startsWith("/admin") && back !== "/admin/login" ? back : "/admin");
    } catch (e) {
      setError(e instanceof LoginError ? e.message : "Sign-in failed. Please try again.");
      setBusy(false);
    }
  };

  return (
    <div className="login">
      <form className="login__card" onSubmit={submit} aria-labelledby="login-title">
        <h1 id="login-title" className="login__title">
          Admin sign-in
        </h1>
        {signedIn ? (
          <p>
            You're signed in. <Link to="/admin">Go to the admin side</Link>.
          </p>
        ) : (
          <>
            <p className="muted">Sign in to approve answers and edit live data.</p>
            <label className="field">
              <span className="field__label">Password</span>
              <input
                type="password"
                autoComplete="current-password"
                required
                maxLength={256}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                aria-invalid={error ? true : undefined}
                aria-describedby={error ? "login-error" : undefined}
              />
            </label>
            {error && (
              <p id="login-error" className="form-error" role="alert">
                {error}
              </p>
            )}
            <button type="submit" className="button button--primary" disabled={busy || !password}>
              {busy ? "Signing in…" : "Sign in"}
            </button>
          </>
        )}
        <p className="login__demo">
          Just looking? <Link to="/admin">Browse the admin side in view-only mode</Link>, no
          password needed.
        </p>
      </form>
    </div>
  );
}
