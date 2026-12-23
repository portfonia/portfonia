import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { catalogs } from "@/locales";

const mocks = vi.hoisted(() => ({
  getAgentConnection: vi.fn(),
  approveAgentConnection: vi.fn(),
  denyAgentConnection: vi.fn(),
  assign: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  getAgentConnection: mocks.getAgentConnection,
  approveAgentConnection: mocks.approveAgentConnection,
  denyAgentConnection: mocks.denyAgentConnection,
  ApiError: class ApiError extends Error {
    constructor(
      public status: number,
      message: string,
    ) {
      super(message);
      this.name = "ApiError";
    }
  },
}));

import { ApiError } from "@/lib/api";
import { ConnectBody } from "./connect-body";

function renderConnect(requestId = "req-123") {
  return render(
    <NextIntlClientProvider locale="en" messages={catalogs.en}>
      <ConnectBody requestId={requestId} />
    </NextIntlClientProvider>,
  );
}

describe("927 /connect consent page", () => {
  const originalLocation = window.location;

  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(window, "location", {
      value: { ...originalLocation, assign: mocks.assign },
      configurable: true,
    });
  });

  afterEach(() => {
    Object.defineProperty(window, "location", {
      value: originalLocation,
      configurable: true,
    });
  });

  it("shows client name and host, preselects managing holdings, approves with chosen permission, and navigates", async () => {
    mocks.getAgentConnection.mockResolvedValue({
      client_name: "Example Client",
      redirect_host: "agent.example",
    });
    mocks.approveAgentConnection.mockResolvedValue({
      redirect_url: "https://agent.example/cb?code=abc&state=s1",
    });
    const user = userEvent.setup();
    renderConnect("req-1");

    const t = catalogs.en.connect;
    expect(await screen.findByRole("heading", { name: t.title.replace("{client}", "Example Client") })).toBeInTheDocument();
    expect(screen.getByText(t.hostNotice.replace("{host}", "agent.example"))).toBeInTheDocument();

    const writeRadio = screen.getByRole("radio", { name: t.permissionWrite });
    const readRadio = screen.getByRole("radio", { name: t.permissionRead });
    expect(writeRadio).toBeChecked();
    expect(readRadio).not.toBeChecked();

    await user.click(readRadio);
    expect(readRadio).toBeChecked();
    await user.click(screen.getByRole("button", { name: t.allow }));

    await waitFor(() => expect(mocks.approveAgentConnection).toHaveBeenCalledWith("req-1", "read_only"));
    expect(mocks.assign).toHaveBeenCalledWith("https://agent.example/cb?code=abc&state=s1");
    // pending stays set while the browser leaves the page
    expect(writeRadio).toBeDisabled();
    expect(readRadio).toBeDisabled();
  });

  it("calls deny on cancel and navigates to the returned URL", async () => {
    mocks.getAgentConnection.mockResolvedValue({
      client_name: "Example Client",
      redirect_host: "agent.example",
    });
    mocks.denyAgentConnection.mockResolvedValue({
      redirect_url: "https://agent.example/cb?error=access_denied",
    });
    const user = userEvent.setup();
    renderConnect("req-2");

    const t = catalogs.en.connect;
    await screen.findByRole("button", { name: t.cancel });
    await user.click(screen.getByRole("button", { name: t.cancel }));

    await waitFor(() => expect(mocks.denyAgentConnection).toHaveBeenCalledWith("req-2"));
    expect(mocks.assign).toHaveBeenCalledWith("https://agent.example/cb?error=access_denied");
  });

  it("shows the expired message when the request is not found", async () => {
    mocks.getAgentConnection.mockRejectedValue(new ApiError(404, "request_not_found"));
    renderConnect("missing-req");

    expect(await screen.findByText(catalogs.en.connect.expired)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: catalogs.en.connect.allow })).not.toBeInTheDocument();
  });

  it("shows the token limit message with a link to /agent on 409", async () => {
    mocks.getAgentConnection.mockResolvedValue({
      client_name: "Example Client",
      redirect_host: "agent.example",
    });
    mocks.approveAgentConnection.mockRejectedValue(new ApiError(409, "token_limit"));
    const user = userEvent.setup();
    renderConnect("req-limit");

    const t = catalogs.en.connect;
    await screen.findByRole("button", { name: t.allow });
    await user.click(screen.getByRole("button", { name: t.allow }));

    expect(await screen.findByText(catalogs.en.agent.tokenLimit)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: t.agentPageLink })).toHaveAttribute("href", "/agent");
    expect(mocks.assign).not.toHaveBeenCalled();
  });
});
