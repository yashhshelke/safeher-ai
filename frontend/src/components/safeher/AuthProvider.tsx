import { createContext, useContext, useEffect, useState } from "react";
import { toast } from "sonner";
import {
  SESSION_EXPIRED_EVENT,
  SESSION_STORAGE_KEY,
  TOKENS_UPDATED_EVENT,
  loginUser,
  logoutUser,
  registerUser,
  type AuthResponse,
  type AuthTokens,
  type AuthUser,
  type LoginRequest,
  type RegisterRequest,
} from "@/lib/safeher-api";

type AuthSession = {
  user: AuthUser;
  tokens: AuthTokens;
};

type AuthContextValue = {
  user: AuthUser | null;
  tokens: AuthTokens | null;
  isAuthenticated: boolean;
  ready: boolean;
  login: (payload: LoginRequest) => Promise<void>;
  register: (payload: RegisterRequest) => Promise<void>;
  updateUser: (user: AuthUser) => void;
  logout: () => void;
};

const STORAGE_KEY = SESSION_STORAGE_KEY;

const AuthContext = createContext<AuthContextValue | null>(null);

function saveSession(session: AuthSession | null) {
  if (!session) {
    window.localStorage.removeItem(STORAGE_KEY);
    return;
  }

  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(session));
}

function readSession() {
  const rawSession = window.localStorage.getItem(STORAGE_KEY);

  if (!rawSession) {
    return null;
  }

  try {
    return JSON.parse(rawSession) as AuthSession;
  } catch {
    return null;
  }
}

async function handleAuthRequest(request: Promise<AuthResponse>) {
  const response = await request;

  return {
    user: response.user,
    tokens: response.tokens,
  } satisfies AuthSession;
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [session, setSession] = useState<AuthSession | null>(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    setSession(readSession());
    setReady(true);
    // The API client refreshes tokens and ends expired sessions outside React.
    const syncTokens = () => setSession(readSession());
    const handleExpired = () => {
      setSession(null);
      toast.error("Session expired", { id: "session-expired", description: "Please sign in again." });
    };
    window.addEventListener(TOKENS_UPDATED_EVENT, syncTokens);
    window.addEventListener(SESSION_EXPIRED_EVENT, handleExpired);
    return () => {
      window.removeEventListener(TOKENS_UPDATED_EVENT, syncTokens);
      window.removeEventListener(SESSION_EXPIRED_EVENT, handleExpired);
    };
  }, []);

  const persistSession = (nextSession: AuthSession | null) => {
    setSession(nextSession);
    saveSession(nextSession);
  };

  const value: AuthContextValue = {
    user: session?.user ?? null,
    tokens: session?.tokens ?? null,
    isAuthenticated: Boolean(session?.tokens?.access),
    ready,
    login: async (payload) => {
      persistSession(await handleAuthRequest(loginUser(payload)));
    },
    register: async (payload) => {
      persistSession(await handleAuthRequest(registerUser(payload)));
    },
    updateUser: (user) => {
      if (!session?.tokens) {
        return;
      }

      persistSession({
        user,
        tokens: session.tokens,
      });
    },
    logout: () => {
      void logoutUser(session?.tokens?.refresh);
      persistSession(null);
    },
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);

  if (!context) {
    throw new Error("useAuth must be used within AuthProvider");
  }

  return context;
}