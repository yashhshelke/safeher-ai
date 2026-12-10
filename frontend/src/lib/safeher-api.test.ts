import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  SESSION_EXPIRED_EVENT,
  SESSION_STORAGE_KEY,
  SessionExpiredError,
  TOKENS_UPDATED_EVENT,
  apiFetch,
  logoutUser,
} from "./safeher-api";

const fetchMock = vi.fn<typeof fetch>();

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function signIn(access = "old-access", refresh: string | null = "old-refresh") {
  window.localStorage.setItem(
    SESSION_STORAGE_KEY,
    JSON.stringify({ user: { id: 1, username: "asha" }, tokens: { access, ...(refresh ? { refresh } : {}) } }),
  );
}

function storedTokens() {
  const raw = window.localStorage.getItem(SESSION_STORAGE_KEY);
  return raw ? JSON.parse(raw).tokens : null;
}

function authHeaderOf(call: number) {
  const init = fetchMock.mock.calls[call][1] as RequestInit;
  return (init.headers as Record<string, string>)["Authorization"];
}

beforeEach(() => {
  window.localStorage.clear();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("apiFetch", () => {
  it("sends the stored access token as a bearer header", async () => {
    signIn("tok-1");
    fetchMock.mockResolvedValueOnce(json({ ok: true }));
    await apiFetch("/api/profile/");
    expect(authHeaderOf(0)).toBe("Bearer tok-1");
  });

  it("sends no Authorization header when signed out", async () => {
    fetchMock.mockResolvedValueOnce(json({ ok: true }));
    await apiFetch("/api/login/", { method: "POST" });
    expect(authHeaderOf(0)).toBeUndefined();
  });

  it("refreshes an expired access token once and retries with the new token", async () => {
    signIn();
    fetchMock
      .mockResolvedValueOnce(json({ detail: "expired" }, 401))
      .mockResolvedValueOnce(json({ access: "new-access", refresh: "new-refresh" }))
      .mockResolvedValueOnce(json({ id: 1 }));
    const updated = vi.fn();
    window.addEventListener(TOKENS_UPDATED_EVENT, updated);

    const res = await apiFetch("/api/profile/");

    expect(res.status).toBe(200);
    expect(String(fetchMock.mock.calls[1][0])).toContain("/api/token/refresh/");
    expect(authHeaderOf(2)).toBe("Bearer new-access");
    expect(storedTokens()).toEqual({ access: "new-access", refresh: "new-refresh" });
    expect(updated).toHaveBeenCalledTimes(1);
    window.removeEventListener(TOKENS_UPDATED_EVENT, updated);
  });

  it("keeps the current refresh token when the server does not rotate it", async () => {
    signIn();
    fetchMock
      .mockResolvedValueOnce(json({}, 401))
      .mockResolvedValueOnce(json({ access: "new-access" }))
      .mockResolvedValueOnce(json({}));
    await apiFetch("/api/profile/");
    expect(storedTokens()).toEqual({ access: "new-access", refresh: "old-refresh" });
  });

  it("ends the session when the refresh token is rejected", async () => {
    signIn();
    fetchMock.mockResolvedValueOnce(json({}, 401)).mockResolvedValueOnce(json({ detail: "bad" }, 401));
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);

    await expect(apiFetch("/api/risk/analyze/", { method: "POST" })).rejects.toBeInstanceOf(SessionExpiredError);

    expect(window.localStorage.getItem(SESSION_STORAGE_KEY)).toBeNull();
    expect(expired).toHaveBeenCalledTimes(1);
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it("ends the session when there is no refresh token", async () => {
    signIn("old-access", null);
    fetchMock.mockResolvedValueOnce(json({}, 401));
    await expect(apiFetch("/api/profile/")).rejects.toBeInstanceOf(SessionExpiredError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("ends the session when the retried request is still unauthorized", async () => {
    signIn();
    fetchMock
      .mockResolvedValueOnce(json({}, 401))
      .mockResolvedValueOnce(json({ access: "new-access" }))
      .mockResolvedValueOnce(json({}, 401));
    await expect(apiFetch("/api/profile/")).rejects.toBeInstanceOf(SessionExpiredError);
    expect(window.localStorage.getItem(SESSION_STORAGE_KEY)).toBeNull();
  });

  it("shares one refresh between parallel requests", async () => {
    signIn();
    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/api/token/refresh/")) return json({ access: "new-access", refresh: "new-refresh" });
      const auth = ((init as RequestInit).headers as Record<string, string>)["Authorization"];
      return auth === "Bearer new-access" ? json({ ok: true }) : json({}, 401);
    });
    const results = await Promise.all([apiFetch("/api/profile/"), apiFetch("/api/contacts/"), apiFetch("/api/risk/history/")]);
    expect(results.map((r) => r.status)).toEqual([200, 200, 200]);
    const refreshCalls = fetchMock.mock.calls.filter(([url]) => String(url).includes("/api/token/refresh/"));
    expect(refreshCalls).toHaveLength(1);
  });

  it("does not try to refresh for a failed login", async () => {
    signIn();
    fetchMock.mockResolvedValueOnce(json({ detail: "bad credentials" }, 401));
    const res = await apiFetch("/api/login/", { method: "POST" });
    expect(res.status).toBe(401);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(window.localStorage.getItem(SESSION_STORAGE_KEY)).not.toBeNull();
  });

  it("returns a 401 unchanged when nobody is signed in", async () => {
    fetchMock.mockResolvedValueOnce(json({}, 401));
    const res = await apiFetch("/api/profile/");
    expect(res.status).toBe(401);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("does not treat other errors as an expired session", async () => {
    signIn();
    fetchMock.mockResolvedValueOnce(json({}, 500));
    const res = await apiFetch("/api/risk/analyze/", { method: "POST" });
    expect(res.status).toBe(500);
    expect(window.localStorage.getItem(SESSION_STORAGE_KEY)).not.toBeNull();
  });
});

describe("logoutUser", () => {
  it("asks the server to blacklist the refresh token", async () => {
    signIn();
    fetchMock.mockResolvedValueOnce(json({ message: "ok" }));
    await logoutUser("old-refresh");
    expect(String(fetchMock.mock.calls[0][0])).toContain("/api/logout/");
    expect(JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string)).toEqual({ refresh: "old-refresh" });
    // Works even when the access token has expired: no bearer header is sent.
    expect(authHeaderOf(0)).toBeUndefined();
  });

  it("never throws when the request fails", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("offline"));
    await expect(logoutUser("old-refresh")).resolves.toBeUndefined();
  });

  it("does nothing without a refresh token", async () => {
    await logoutUser(undefined);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
