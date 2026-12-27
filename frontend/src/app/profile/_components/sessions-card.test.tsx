import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { signOut, replace, logout } = vi.hoisted(() => ({
  signOut: vi.fn(),
  replace: vi.fn(),
  logout: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace, refresh: vi.fn() }),
  usePathname: () => "/profile",
}));
vi.mock("@/lib/auth-actions", () => ({ logout }));
vi.mock("@/lib/supabase/browser", () => ({
  createClient: () => ({ auth: { signOut } }),
}));

import { LocaleProvider } from "@/app/_components/locale-provider";
import { SessionsCard } from "./sessions-card";

const SESSIONS = [
  {
    id: "sess-current",
    browser: "Chrome",
    os: "Windows",
    signed_in_at: "2026-12-26T10:00:00-05:00",
    last_seen_at: "2026-12-26T11:00:00-05:00",
    remembered: true,
    current: true,
  },
  {
    id: "sess-other",
    browser: null,
    os: null,
    signed_in_at: "2026-12-25T10:00:00-05:00",
    last_seen_at: "2026-12-25T12:00:00-05:00",
    remembered: false,
    current: false,
  },
];

describe("SessionsCard", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    vi.clearAllMocks();
    signOut.mockResolvedValue({ error: null });
    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/api/me/sessions" && (!init?.method || init.method === "GET")) {
        return Response.json(SESSIONS);
      }
      return new Response(null, { status: 204 });
    });
    vi.stubGlobal("fetch", fetchMock);
  });

  it("renders signed-in devices, signs out a single other device, and signs out all devices", async () => {
    const user = userEvent.setup();
    render(
      <LocaleProvider routeLocale={null}>
        <SessionsCard />
      </LocaleProvider>,
    );

    expect(await screen.findByText(/Chrome on Windows/i)).toBeInTheDocument();
    expect(screen.getByText(/Unknown device/i)).toBeInTheDocument();
    expect(screen.getByText(/This device/i)).toBeInTheDocument();
    expect(screen.getByText(/30 days/i)).toBeInTheDocument();

    // Only the non-current device has a Sign out button.
    const signOutButtons = screen.getAllByRole("button", { name: /^Sign out$/i });
    expect(signOutButtons).toHaveLength(1);
    await user.click(signOutButtons[0]);
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/me/sessions/sess-other",
        expect.objectContaining({ method: "DELETE" }),
      ),
    );

    // Sign out all devices opens confirmation dialog with /agent link, then revokes all + global signOut + replace("/login").
    await user.click(screen.getByRole("button", { name: /Sign out all devices/i }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByRole("link", { name: /AI Agent page/i })).toHaveAttribute(
      "href",
      "/agent",
    );
    await user.click(within(dialog).getByRole("button", { name: /Sign out all devices/i }));

    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/me/sessions",
      expect.objectContaining({ method: "DELETE" }),
    );
    expect(signOut).toHaveBeenCalledWith({ scope: "global" });
  });

  it("calls logout('expired') on 401 when signing out a device", async () => {
    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/api/me/sessions" && (!init?.method || init.method === "GET")) {
        return Response.json(SESSIONS);
      }
      return new Response(null, { status: 401 });
    });
    const user = userEvent.setup();
    render(
      <LocaleProvider routeLocale={null}>
        <SessionsCard />
      </LocaleProvider>,
    );

    const signOutBtn = await screen.findByRole("button", { name: /^Sign out$/i });
    await user.click(signOutBtn);

    await waitFor(() => expect(logout).toHaveBeenCalledWith("expired"));
  });
});
