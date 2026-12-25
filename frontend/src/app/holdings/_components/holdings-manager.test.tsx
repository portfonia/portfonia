import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { uploadHoldings, confirmHoldings, exportHoldings, downloadHoldingsTemplate, downloadFile, push } =
  vi.hoisted(() => ({
    uploadHoldings: vi.fn(),
    confirmHoldings: vi.fn(),
    exportHoldings: vi.fn(),
    downloadHoldingsTemplate: vi.fn(),
    downloadFile: vi.fn(),
    push: vi.fn(),
  }));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    uploadHoldings,
    confirmHoldings,
    exportHoldings,
    downloadHoldingsTemplate,
  };
});
vi.mock("@/lib/template", async () => {
  const actual = await vi.importActual<typeof import("@/lib/template")>("@/lib/template");
  return { ...actual, downloadFile };
});
vi.mock("next/navigation", () => ({ usePathname: () => window.location.pathname, useRouter: () => ({ push }) }));
// lib/api.ts's real (importActual'd) exports now import logout() from
// auth-actions.ts, which pulls in the server-only-guarded Supabase server
// client — that throws when bundled into a Client Component test unless
// mocked here (same pattern as get-started-menu.test.tsx).
vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));

import { catalogs } from "@/locales";
import { LocaleProvider } from "@/app/_components/locale-provider";
import { ApiError, type HoldingOut, type UploadPreview } from "@/lib/api";
import { HoldingsManager } from "./holdings-manager";

const _PREVIEW: UploadPreview = {
  valid_rows: [
    {
      name: "Apple Inc.",
      ticker: "AAPL",
      fund_code: null,
      currency: "USD",
      shares: 10,
      avg_cost: 150,
      current_value: null,
      pricing_mode: "auto",
      asset_type: "stock",
      broker: "Fidelity",
      account: null,
      portfolio: null,
      notes: null,
      issues: [],
      confidence: 1,
      capture_supported: true,
    },
  ],
  issue_rows: [],
  broker_groups: [],
  unsupported_capture_count: 0,
};

const _CONFIRMED: HoldingOut[] = [];

function renderManager(mode?: "onboarding" | "normal", initialHoldings: HoldingOut[] = []) {
  return render(
    <LocaleProvider routeLocale={null}>
      <HoldingsManager initialHoldings={initialHoldings} mode={mode} />
    </LocaleProvider>,
  );
}

async function uploadAndSave(user: ReturnType<typeof userEvent.setup>) {
  const input = document.querySelector('input[type="file"]') as HTMLInputElement;
  const file = new File(["content"], "holdings.md", { type: "text/markdown" });
  await user.upload(input, file);
  await screen.findByText(/parsed holdings/i);
  await user.click(screen.getByRole("button", { name: /append to holdings/i }));
}

function withLocaleStorage(initial?: string) {
  const store = new Map<string, string>();
  if (initial) store.set("portfonia:locale", initial);
  Object.defineProperty(window, "localStorage", {
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
      clear: () => store.clear(),
    },
    configurable: true,
  });
}

describe("HoldingsManager", () => {
  beforeEach(() => {
    push.mockClear();
    uploadHoldings.mockClear();
    confirmHoldings.mockClear();
    exportHoldings.mockClear();
    downloadHoldingsTemplate.mockClear();
    downloadFile.mockClear();
    uploadHoldings.mockResolvedValue(_PREVIEW);
    confirmHoldings.mockResolvedValue(_CONFIRMED);
    exportHoldings.mockResolvedValue({ blob: new Blob(["x"]), filename: "holdings.md" });
    downloadHoldingsTemplate.mockResolvedValue(new Blob(["x"]));
  });

  it("normal mode: renders the agent card, then Current holdings, then the upload card (#921)", () => {
    renderManager("normal");
    const agentHeading = screen.getByText(catalogs.en.holdings.agentCardTitle);
    const createLink = screen.getByRole("link", { name: catalogs.en.holdings.agentCardCreate });
    const guideLink = screen.getByRole("link", { name: catalogs.en.holdings.agentCardGuide });
    const currentHeading = screen.getByText(catalogs.en.holdings.currentHeading);
    const uploadHeading = screen.getByText(catalogs.en.holdings.uploadHeading);
    expect(screen.getByText(catalogs.en.holdings.agentCardBody)).toBeInTheDocument();
    expect(createLink).toHaveAttribute("href", "/agent");
    expect(guideLink).toHaveAttribute("href", "/agent/guide");
    expect(
      agentHeading.compareDocumentPosition(currentHeading) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      currentHeading.compareDocumentPosition(uploadHeading) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("944 the agent card links keep the page language", () => {
    render(<LocaleProvider routeLocale="zh-Hans"><HoldingsManager initialHoldings={[]} mode="normal" /></LocaleProvider>);
    const copy = catalogs["zh-Hans"].holdings;
    expect(screen.getByRole("link", { name: copy.agentCardCreate })).toHaveAttribute("href", "/zh-Hans/agent");
    expect(screen.getByRole("link", { name: copy.agentCardGuide })).toHaveAttribute("href", "/zh-Hans/agent/guide");
  });

  it("onboarding mode: renders the agent card, then the Edit holdings link, then the upload card (#921)", () => {
    renderManager("onboarding");
    const agentHeading = screen.getByText(catalogs.en.holdings.agentCardTitle);
    const createLink = screen.getByRole("link", { name: catalogs.en.holdings.agentCardCreate });
    const guideLink = screen.getByRole("link", { name: catalogs.en.holdings.agentCardGuide });
    const editLink = screen.getByRole("link", { name: catalogs.en.holdings.editHoldings });
    const uploadHeading = screen.getByText(catalogs.en.holdings.uploadHeading);
    expect(screen.getByText(catalogs.en.holdings.agentCardBody)).toBeInTheDocument();
    expect(createLink).toHaveAttribute("href", "/agent");
    expect(guideLink).toHaveAttribute("href", "/agent/guide");
    expect(editLink).toHaveAttribute("href", "/holdings/edit");
    expect(
      agentHeading.compareDocumentPosition(editLink) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      editLink.compareDocumentPosition(uploadHeading) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("normal mode (default): shows Current holdings and Download template, Append stays on the page", async () => {
    const user = userEvent.setup();
    renderManager();
    // Exact match: appendHint's frozen copy ("...after your current
    // holdings...") also contains this substring and now renders
    // unconditionally near the mode selector (issue #319 items 10-11), so
    // a case-insensitive substring match would hit both.
    expect(screen.getByText("Current holdings")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /download template/i })).toBeInTheDocument();

    await uploadAndSave(user);

    await waitFor(() =>
      expect(confirmHoldings).toHaveBeenCalledWith(_PREVIEW.valid_rows, "append"),
    );
    expect(push).not.toHaveBeenCalled();
  });

  it("onboarding mode: hides Current holdings and Download template (issue #221 §2.3)", () => {
    renderManager("onboarding");
    expect(screen.queryByText("Current holdings")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /download template/i }),
    ).not.toBeInTheDocument();
  });

  it("onboarding mode: Skip for now links to /welcome without saving (issue #280 §9.1)", () => {
    renderManager("onboarding");
    const skip = screen.getByRole("link", { name: /skip for now/i });
    expect(skip).toHaveAttribute("href", "/welcome");
    expect(confirmHoldings).not.toHaveBeenCalled();
  });

  it("normal mode: no onboarding skip link", () => {
    renderManager();
    expect(screen.queryByRole("link", { name: /skip for now/i })).not.toBeInTheDocument();
  });

  it("onboarding mode: has an Edit holdings link to /holdings/edit, since the Current holdings card (and its own copy of that button) is hidden during onboarding (PR #321 review round 3)", () => {
    renderManager("onboarding");
    const editLink = screen.getByRole("link", { name: /edit holdings/i });
    expect(editLink).toHaveAttribute("href", "/holdings/edit");
  });

  it("onboarding mode: Save navigates to /welcome (issue #221 §2.3)", async () => {
    const user = userEvent.setup();
    renderManager("onboarding");

    await uploadAndSave(user);

    await waitFor(() => expect(push).toHaveBeenCalledWith("/welcome"));
  });

  it("shows a non-blocking heads-up when some rows are not auto-priced (issue #311)", async () => {
    const user = userEvent.setup();
    uploadHoldings.mockResolvedValue({
      ..._PREVIEW,
      unsupported_capture_count: 1,
      valid_rows: [
        _PREVIEW.valid_rows[0],
        {
          name: "BHP Group",
          ticker: "BHP.AX",
          fund_code: null,
          currency: "AUD",
          shares: 10,
          avg_cost: 40,
          current_value: null,
          pricing_mode: "auto",
          asset_type: "stock",
          broker: "IBKR",
          account: null,
          portfolio: null,
          notes: null,
          issues: [],
          confidence: 1,
          capture_supported: false,
        },
      ],
    });
    renderManager();
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["content"], "holdings.md", { type: "text/markdown" });
    await user.upload(input, file);
    expect(await screen.findByText(/not auto-priced yet/i)).toBeInTheDocument();
    expect(screen.getByText(/market not supported/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /append to holdings/i })).toBeEnabled();
  });

  it("normal mode: Replace all asks for a second confirm then confirms with mode=replace", async () => {
    const user = userEvent.setup();
    renderManager();
    await user.click(screen.getByRole("button", { name: /^replace$/i }));
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["content"], "holdings.md", { type: "text/markdown" });
    await user.upload(input, file);
    await screen.findByText(/parsed holdings/i);
    await user.click(screen.getByRole("button", { name: /replace all holdings/i }));
    expect(confirmHoldings).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: /^replace all$/i }));
    await waitFor(() =>
      expect(confirmHoldings).toHaveBeenCalledWith(_PREVIEW.valid_rows, "replace"),
    );
  });

  describe("append/replace mode selection (issue #319 items 10-11)", () => {
    it("defaults to append mode and shows the appendHint callout before any file is chosen", () => {
      renderManager();
      expect(screen.getByRole("button", { name: /^append$/i })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      expect(
        screen.getByText(/append adds these rows after your current holdings/i),
      ).toBeInTheDocument();
    });

    it("hides the appendHint callout once replace mode is selected", async () => {
      const user = userEvent.setup();
      renderManager();
      await user.click(screen.getByRole("button", { name: /^replace$/i }));
      expect(
        screen.queryByText(/append adds these rows after your current holdings/i),
      ).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: /^replace$/i })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    });

    it("shows a mode-agnostic replaceHint callout (no row count) once replace mode is selected (issue #323 item 1)", async () => {
      const user = userEvent.setup();
      renderManager();
      expect(screen.queryByText(/deletes all your current holdings/i)).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: /^replace$/i }));
      expect(screen.getByText(/deletes all your current holdings/i)).toBeInTheDocument();
      // Mode-agnostic pre-parse note must never claim a row count — that
      // stays the job of the post-parse replaceConfirmBody dialog, which is
      // the only place the real parsed count is known (issue #323 item 1).
      expect(screen.queryByText(/\d+ (row|unparsed row)/i)).not.toBeInTheDocument();
    });

    it("the mode is chosen before file selection — no file input interaction needed to pick it", () => {
      renderManager();
      const input = document.querySelector('input[type="file"]') as HTMLInputElement;
      // The mode selector renders in the DOM before (above) the file input.
      const selector = screen.getByRole("button", { name: /^append$/i });
      expect(
        selector.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    });
  });

  it("normal mode: links to the edit-holdings page from the current list", () => {
    renderManager();
    expect(screen.getByRole("link", { name: /edit holdings/i })).toHaveAttribute(
      "href",
      "/holdings/edit",
    );
  });

  it("issues dialog save uses append even after opening replace", async () => {
    const user = userEvent.setup();
    const withIssues = {
      ..._PREVIEW,
      issue_rows: [{ raw: "bad", reason: "nope" }],
    };
    uploadHoldings.mockResolvedValue(withIssues);
    renderManager();
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["content"], "holdings.md", { type: "text/markdown" });
    await user.upload(input, file);
    await screen.findByText(/parsed holdings/i);
    await user.click(screen.getByRole("button", { name: /append to holdings/i }));
    await user.click(screen.getByRole("button", { name: /discard and save/i }));
    await waitFor(() =>
      expect(confirmHoldings).toHaveBeenCalledWith(withIssues.valid_rows, "append"),
    );
  });

  it("replace dialog mentions the unparsed row count", async () => {
    const user = userEvent.setup();
    const withIssues = {
      ..._PREVIEW,
      issue_rows: [{ raw: "bad", reason: "nope" }],
    };
    uploadHoldings.mockResolvedValue(withIssues);
    renderManager();
    await user.click(screen.getByRole("button", { name: /^replace$/i }));
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["content"], "holdings.md", { type: "text/markdown" });
    await user.upload(input, file);
    await screen.findByText(/parsed holdings/i);
    await user.click(screen.getByRole("button", { name: /replace all holdings/i }));
    expect(screen.getByText(/1 unparsed row will also be discarded/i)).toBeInTheDocument();
  });

  describe("export/template follow the UI locale, not the report language (issue #319 item 9)", () => {
    it("passes the current UI locale (default en) to exportHoldings/downloadHoldingsTemplate", async () => {
      const user = userEvent.setup();
      renderManager(undefined, [
        {
          id: "1",
          name: "Apple",
          ticker: "AAPL",
          fund_code: null,
          currency: "USD",
          shares: "1",
          avg_cost: "1",
          current_value: null,
          pricing_mode: "auto",
          asset_type: "stock",
          capture_supported: true,
          broker: null,
          account: null,
          portfolio: null,
          notes: null,
          last_manual_update: null,
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:00Z",
        },
      ]);
      await user.click(screen.getByRole("button", { name: /download template/i }));
      await waitFor(() => expect(downloadHoldingsTemplate).toHaveBeenCalledWith("en"));
      // #679: the confirmation dialog is modal; dismiss it before the next click.
      await screen.findByRole("alertdialog");
      await user.keyboard("{Escape}");
      await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());

      await user.click(screen.getByRole("button", { name: /export current holdings/i }));
      await waitFor(() => expect(exportHoldings).toHaveBeenCalledWith("en"));
    });

    it.each([
      ["zh-Hans", "zh"],
      ["zh-Hant", "zh-Hant"],
    ] as const)("passes UI locale %s to both download buttons as %s (#585)", async (locale, expected) => {
      withLocaleStorage(locale);
      const user = userEvent.setup();
      renderManager(undefined, [
        {
          id: "1",
          name: "Apple",
          ticker: "AAPL",
          fund_code: null,
          currency: "USD",
          shares: "1",
          avg_cost: "1",
          current_value: null,
          pricing_mode: "auto",
          asset_type: "stock",
          capture_supported: true,
          broker: null,
          account: null,
          portfolio: null,
          notes: null,
          last_manual_update: null,
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:00Z",
        },
      ]);
      await user.click(screen.getByRole("button", { name: catalogs[locale].holdings.downloadTemplate }));
      await waitFor(() => expect(downloadHoldingsTemplate).toHaveBeenCalledWith(expected));
      await screen.findByRole("alertdialog");
      await user.keyboard("{Escape}");
      await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
      await user.click(screen.getByRole("button", { name: catalogs[locale].holdings.exportButton }));
      await waitFor(() => expect(exportHoldings).toHaveBeenCalledWith(expected));
    });
  });
  it("export and template each ask for confirmation before saving (#679)", async () => {
    const holding: HoldingOut = {
      id: "h1", name: "Apple", ticker: "AAPL", fund_code: null, currency: "USD",
      shares: "1", avg_cost: "1", current_value: null, pricing_mode: "auto",
      asset_type: "stock", capture_supported: true, broker: null, account: null,
      portfolio: null, notes: null, last_manual_update: null,
      created_at: "2026-10-06T00:00:00Z", updated_at: "2026-10-06T00:00:00Z",
    };
    // Earlier locale tests leave a zh-* store installed; pin English here.
    withLocaleStorage();
    const exportBlob = new Blob(["x"]);
    exportHoldings.mockResolvedValue({ blob: exportBlob, filename: "holdings-export.md" });
    const user = userEvent.setup();
    renderManager("normal", [holding]);

    await user.click(screen.getByRole("button", { name: /export current holdings/i }));
    let dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Current holdings export (re-importable)");
    expect(dialog).toHaveTextContent("holdings-export.md");
    expect(downloadFile).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: /^download$/i }));
    expect(downloadFile).toHaveBeenCalledExactlyOnceWith(exportBlob, "holdings-export.md");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: /download template/i }));
    dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Holdings upload template");
    expect(dialog).toHaveTextContent("holdings-template.md");
    await user.click(within(dialog).getByRole("button", { name: /cancel/i }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(downloadFile).toHaveBeenCalledTimes(1);
  });

  it("template saves the fetched blob as holdings-template.md only on confirm (#679)", async () => {
    withLocaleStorage();
    const templateBlob = new Blob(["template"]);
    downloadHoldingsTemplate.mockResolvedValue(templateBlob);
    const user = userEvent.setup();
    renderManager("normal");

    await user.click(screen.getByRole("button", { name: /download template/i }));
    const dialog = await screen.findByRole("alertdialog");
    expect(downloadFile).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: /^download$/i }));

    expect(downloadFile).toHaveBeenCalledExactlyOnceWith(templateBlob, "holdings-template.md");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });

  it("without an active subscription hides file input and links to /profile (#932)", () => {
    withLocaleStorage();
    const holdingsCopy = catalogs.en.holdings;
    render(
      <LocaleProvider routeLocale={null}>
        <HoldingsManager initialHoldings={[]} canUpload={false} />
      </LocaleProvider>,
    );

    expect(screen.getByText(catalogs.en.holdings.uploadHeading)).toBeInTheDocument();
    expect(screen.getByText(holdingsCopy.uploadSubscriptionRequired)).toBeInTheDocument();
    const planLink = screen.getByRole("link", { name: holdingsCopy.uploadChoosePlan });
    expect(planLink).toHaveAttribute("href", "/profile");
    expect(document.querySelector('input[type="file"]')).toBeNull();
  });

  it("shows the subscription message when upload returns 403 (#932)", async () => {
    withLocaleStorage();
    const holdingsCopy = catalogs.en.holdings;
    uploadHoldings.mockRejectedValue(new ApiError(403, "subscription_required"));
    const user = userEvent.setup();
    render(
      <LocaleProvider routeLocale={null}>
        <HoldingsManager initialHoldings={[]} canUpload />
      </LocaleProvider>,
    );

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input).not.toBeNull();
    await user.upload(input, new File(["content"], "holdings.md", { type: "text/markdown" }));

    expect(await screen.findByText(holdingsCopy.uploadSubscriptionRequired)).toBeInTheDocument();
  });
});
