export type AuthUser = {
  id: number;
  username: string;
  email?: string;
  phone?: string;
  first_name?: string;
  last_name?: string;
  is_verified?: boolean;
  created_at?: string;
  updated_at?: string;
};

export type AuthTokens = { access: string; refresh?: string };

export type AuthResponse = { user: AuthUser; tokens: AuthTokens };

export type LoginRequest = { username?: string; phone?: string; password: string };
export type RegisterRequest = {
  username: string;
  password: string;
  password_confirm: string;
  email?: string;
  phone?: string;
  first_name?: string;
  last_name?: string;
  emergency_contact_name?: string;
  emergency_contact_phone?: string;
  emergency_contact_email?: string;
  emergency_contact_relationship?: string;
};

export const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || (import.meta.env.DEV ? "" : "https://safeher-ai-xzqa.onrender.com");

/** localStorage key holding the signed-in session ({ user, tokens }). */
export const SESSION_STORAGE_KEY = "safeher-auth-session";
/** Fired when the stored tokens were replaced after a successful refresh. */
export const TOKENS_UPDATED_EVENT = "safeher:tokens-updated";
/** Fired when the session can no longer be refreshed and was cleared. */
export const SESSION_EXPIRED_EVENT = "safeher:session-expired";

/** Thrown when a request needs a signed-in user but the session has ended. */
export class SessionExpiredError extends Error {
  constructor() {
    super("Your session has expired. Please sign in again.");
    this.name = "SessionExpiredError";
  }
}

type StoredSession = { user?: unknown; tokens?: AuthTokens };

function readStoredSession(): StoredSession | null {
  try {
    const raw = window.localStorage.getItem(SESSION_STORAGE_KEY);
    return raw ? (JSON.parse(raw) as StoredSession) : null;
  } catch {
    return null;
  }
}

export function getAuthHeaders(): Record<string, string> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  const token = readStoredSession()?.tokens?.access;
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  return headers;
}

function buildUrl(path: string): string {
  const base = API_BASE_URL.endsWith("/") ? API_BASE_URL.slice(0, -1) : API_BASE_URL;
  return `${base}${path.startsWith("/") ? path : `/${path}`}`;
}

/** Paths where a 401 means "bad credentials", not "expired session". */
const AUTH_PATHS = ["/api/login/", "/api/register/", "/api/token/refresh/"];

let refreshInFlight: Promise<boolean> | null = null;

async function performRefresh(): Promise<boolean> {
  const session = readStoredSession();
  const refresh = session?.tokens?.refresh;
  if (!session || !refresh) return false;
  try {
    const res = await fetch(buildUrl("/api/token/refresh/"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh }),
    });
    if (!res.ok) return false;
    const data = (await res.json()) as { access?: string; refresh?: string };
    if (!data.access) return false;
    // The backend rotates refresh tokens, so keep the new one when it is returned.
    const next: StoredSession = { ...session, tokens: { access: data.access, refresh: data.refresh ?? refresh } };
    window.localStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(next));
    window.dispatchEvent(new Event(TOKENS_UPDATED_EVENT));
    return true;
  } catch {
    return false;
  }
}

/** One refresh at a time, so parallel 401s do not reuse a rotated refresh token. */
function refreshSession(): Promise<boolean> {
  if (!refreshInFlight) {
    refreshInFlight = performRefresh().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

function endSession(): void {
  window.localStorage.removeItem(SESSION_STORAGE_KEY);
  window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
}

/**
 * fetch() against the SafeHer API with the signed-in user's bearer token.
 * On a 401 for a signed-in user it refreshes the access token once and retries.
 * If the session cannot be refreshed it is cleared and SessionExpiredError is thrown.
 */
export async function apiFetch(path: string, options: RequestInit = {}): Promise<Response> {
  const send = () =>
    fetch(buildUrl(path), {
      ...options,
      headers: { ...getAuthHeaders(), ...options.headers },
    });
  const response = await send();
  const hadToken = Boolean(readStoredSession()?.tokens?.access);
  if (response.status !== 401 || !hadToken || AUTH_PATHS.includes(path)) {
    return response;
  }
  if (await refreshSession()) {
    const retried = await send();
    if (retried.status !== 401) return retried;
  }
  endSession();
  throw new SessionExpiredError();
}

async function handleApiError(res: Response, defaultMsg: string): Promise<never> {
  try {
    const contentType = res.headers.get("content-type");
    if (contentType && contentType.includes("application/json")) {
      const data = await res.json();
      if (data && typeof data === "object") {
        if (data.detail) {
          throw new Error(data.detail);
        }
        // Extract the first validation error if present
        const firstKey = Object.keys(data)[0];
        if (firstKey) {
          const errorVal = data[firstKey];
          const errorMsg = Array.isArray(errorVal) ? errorVal[0] : errorVal;
          if (typeof errorMsg === "string") {
            // Capitalize field name for better readability
            const fieldName = firstKey.charAt(0).toUpperCase() + firstKey.slice(1).replace(/_/g, " ");
            throw new Error(`${fieldName}: ${errorMsg}`);
          }
        }
      }
    } else {
      // Fallback for HTML error pages (e.g. Django debug page)
      const text = await res.text();
      const match = text.match(/<title>([\s\S]*?)<\/title>/i) || text.match(/<h1>([\s\S]*?)<\/h1>/i);
      if (match && match[1]) {
        throw new Error(`Server Error: ${match[1].trim()}`);
      }
    }
  } catch (e) {
    if (e instanceof Error) throw e;
  }
  throw new Error(defaultMsg);
}

export async function loginUser(payload: LoginRequest): Promise<AuthResponse> {
  const res = await apiFetch(`/api/login/`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    await handleApiError(res, "Login failed");
  }
  return res.json();
}

export async function registerUser(payload: RegisterRequest): Promise<AuthResponse> {
  const res = await apiFetch(`/api/register/`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    await handleApiError(res, "Register failed");
  }
  return res.json();
}

// Types used elsewhere — lightweight placeholders
export type EmbeddedAgentAction = {
  id?: number;
  action_type: string;
  reason: string;
  priority: number;
  payload?: Record<string, unknown>;
  status?: string;
  executed_at?: string;
};
export type NearbyPlace = {
  name: string;
  latitude: number;
  longitude: number;
  place_type?: string;
  address?: string;
  /** Distance from user in metres (when available) */
  distance_m?: number;
};
export type AgentActionType = string;

export type AreaType = "normal" | "crowded" | "isolated";

export type SafeHerLocation = {
  latitude: number;
  longitude: number;
  label?: string | null;
  areaType?: AreaType;
  timeOfDay?: "day" | "night";
};

export type SafetyStatus = "Safe" | "Moderate" | "High Risk";
export type TimeOfDay = "day" | "night";

export type MLFactors = Record<string, number>;

/** Per-factor score contributions, as returned by `MLEngine._factor_breakdown`. */
export type RiskFactorsDetail = {
  night_factor: number;
  area_factor: number;
  movement_factor: number;
  deviation_factor: number;
  unsafe_zone_factor: number;
  sos_override: number;
  max_possible: {
    night: number;
    area: number;
    movement: number;
    deviation: number;
    unsafe: number;
  };
};

export type RiskAnalysisResponse = {
  safety_score: number;
  risk_score: number;
  risk_level: SafetyStatus;
  alert_triggered: boolean;
  recommended_action: string;
  analyzed_at: string;
  location: SafeHerLocation & { latitude: number; longitude: number };
  factors?: MLFactors;
  confidence?: number;
  risk_factors_detail?: RiskFactorsDetail;
  nearby_safe_places?: NearbyPlace[];
  agent_actions?: EmbeddedAgentAction[];
};

export type AnalyzeRiskRequest = {
  demoNight: boolean;
  demoIsolated: boolean;
  location: SafeHerLocation;
  source: "auto" | "manual" | "sos";
  sosTriggered: boolean;
  sessionId: string;
  speedKmh: number;
  routeDeviationKm: number;
  unsafeZoneProximity: string;
};
export type TriggerAgentRequest = {
  riskScore: number;
  riskLevel: SafetyStatus;
  latitude: number;
  longitude: number;
  sessionId: string;
  sosTriggered: boolean;
  factors?: MLFactors;
};
export async function analyzeRisk(payload: AnalyzeRiskRequest): Promise<RiskAnalysisResponse> {
  const res = await apiFetch(`/api/risk/analyze/`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error("analyzeRisk failed");
  return res.json();
}

export async function triggerAgent(payload: TriggerAgentRequest): Promise<{ actions: EmbeddedAgentAction[] }> {
  const res = await apiFetch(`/api/agent/trigger/`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error("triggerAgent failed");
  return res.json();
}

export async function activateSOS(payload: { latitude: number; longitude: number; sessionId?: string; riskScore?: number; message?: string }): Promise<Record<string, unknown>> {
  const res = await apiFetch(`/api/sos/activate/`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error("activateSOS failed");
  return res.json();
}

// Account / profile / contacts API (used by AccountSection)
export type EmergencyContact = {
  id: number;
  name: string;
  phone: string;
  email?: string | null;
  relationship?: string;
  is_primary?: boolean;
  created_at?: string;
};

export type ProfileUpdateRequest = { email?: string; first_name?: string; last_name?: string; phone?: string };

export async function getProfile(): Promise<AuthUser> {
  const res = await apiFetch(`/api/profile/`, { method: "GET" });
  if (!res.ok) throw new Error("getProfile failed");
  return res.json();
}

export async function updateProfile(payload: ProfileUpdateRequest): Promise<AuthUser> {
  const res = await apiFetch(`/api/profile/`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error("updateProfile failed");
  return res.json();
}

export async function listEmergencyContacts(): Promise<{ contacts: EmergencyContact[] }> {
  const res = await apiFetch(`/api/contacts/`, { method: "GET" });
  if (!res.ok) throw new Error("listEmergencyContacts failed");
  return res.json();
}

export async function createEmergencyContact(payload: { name: string; phone: string; email?: string; relationship?: string; is_primary?: boolean }): Promise<EmergencyContact> {
  const res = await apiFetch(`/api/contacts/`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error("createEmergencyContact failed");
  return res.json();
}

export async function updateEmergencyContact(id: number, payload: Partial<{ name: string; phone: string; email?: string; relationship?: string; is_primary?: boolean }>): Promise<EmergencyContact> {
  const res = await apiFetch(`/api/contacts/${id}/`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error("updateEmergencyContact failed");
  return res.json();
}

export async function deleteEmergencyContact(id: number): Promise<void> {
  const res = await apiFetch(`/api/contacts/${id}/`, { method: "DELETE" });
  if (!res.ok) throw new Error("deleteEmergencyContact failed");
  return;
}

/** Best effort: blacklist the refresh token on the server. Never throws. */
export async function logoutUser(refresh?: string): Promise<void> {
  if (!refresh) return;
  try {
    // No Authorization header: the refresh token is the credential, and an expired
    // access token in the header would make the server reject the request with 401.
    await fetch(buildUrl("/api/logout/"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh }),
    });
  } catch {
    // Offline or expired: the local session is cleared regardless.
  }
}
