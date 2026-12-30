import { useCallback, useEffect, useState } from "react";
import "./App.css";
import App from "./App";
import { getMe, logout, setUnauthorizedHandler, type User } from "./api";
import Login from "./Login";

/**
 * The app if signed in, otherwise the sign-in screen (Phase 11-3).
 * On first open, GET /me asks whether the session cookie is still valid. The cookie is HttpOnly, so the screen (JavaScript)
 * cannot see it directly: asking the server is the only way.
 * Any request returning 401 (session expired, password reset elsewhere) goes back to the sign-in screen.
 */
export default function AuthGate() {
  const [user, setUser] = useState<User | null | undefined>(undefined); // undefined = still checking
  const [offline, setOffline] = useState(false);

  const check = useCallback(() => {
    getMe()
      .then((u) => { setUser(u); setOffline(false); })
      .catch(() => setOffline(true)); // the server cannot be reached: show 'not connected', not the sign-in screen
  }, []);

  useEffect(() => {
    check();
    setUnauthorizedHandler(() => setUser(null));
    return () => setUnauthorizedHandler(null);
  }, [check]);

  const signOut = async () => {
    try {
      await logout();
    } finally {
      setUser(null);
    }
  };

  if (offline) {
    return (
      <div className="login-page">
        <p className="error">Cannot reach the API server.</p>
        <button type="button" onClick={check}>Try again</button>
      </div>
    );
  }
  if (user === undefined) return <div className="login-page"><p className="hint">Loading…</p></div>;
  if (user === null) return <Login onSignedIn={setUser} />;
  // key: signing in again as someone else resets app state (so the previous person's answers do not remain)
  return <App key={user.id} user={user} onSignOut={signOut} onUserChange={setUser} />;
}