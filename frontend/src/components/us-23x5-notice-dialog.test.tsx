import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));

import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
import {
  US_23X5_NOTICE_STORAGE_PREFIX,
  Us23x5NoticeDialog,
} from "./us-23x5-notice-dialog";

const originalLocalStorage = Object.getOwnPropertyDescriptor(window, "localStorage");
let stored = new Map<string, string>();

function installMemoryStorage() {
  stored = new Map<string, string>();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => {
        stored.set(key, value);
      },
      removeItem: (key: string) => {
        stored.delete(key);
      },
      clear: () => {
        stored.clear();
      },
    },
  });
}

beforeEach(() => {
  installMemoryStorage();
});

afterEach(() => {
  if (originalLocalStorage) {
    Object.defineProperty(window, "localStorage", originalLocalStorage);
  }
});

describe("Us23x5NoticeDialog (#902)", () => {
  const email = "Alice@Example.com";
  const storageKey = `${US_23X5_NOTICE_STORAGE_PREFIX}alice@example.com`;

  it("opens for an authenticated user when not previously dismissed, with checkbox unchecked", async () => {
    render(
      <LocaleProvider routeLocale="en">
        <Us23x5NoticeDialog email={email} />
      </LocaleProvider>,
    );

    const dialog = await screen.findByRole("alertdialog");
    const copy = catalogs.en.us23x5Notice;
    expect(dialog).toHaveTextContent(copy.title);
    expect(dialog).toHaveTextContent(copy.signOff);

    const checkbox = within(dialog).getByRole("checkbox", { name: copy.dontShowAgain });
    expect(checkbox).not.toBeChecked();

    expect(
      within(dialog).getByRole("button", { name: copy.acknowledge }),
    ).toBeInTheDocument();
  });

  it("closes without persisting when Don't show again is unchecked", async () => {
    const user = userEvent.setup();
    render(
      <LocaleProvider routeLocale="en">
        <Us23x5NoticeDialog email={email} />
      </LocaleProvider>,
    );

    const dialog = await screen.findByRole("alertdialog");
    const copy = catalogs.en.us23x5Notice;

    await user.click(within(dialog).getByRole("button", { name: copy.acknowledge }));

    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    });
    expect(stored.get(storageKey)).toBeUndefined();
  });

  it("persists per-account dismissal when checked and suppresses future mounts for that account only", async () => {
    const user = userEvent.setup();
    const { unmount } = render(
      <LocaleProvider routeLocale="en">
        <Us23x5NoticeDialog email={email} />
      </LocaleProvider>,
    );

    const dialog = await screen.findByRole("alertdialog");
    const copy = catalogs.en.us23x5Notice;

    await user.click(within(dialog).getByRole("checkbox", { name: copy.dontShowAgain }));
    await user.click(within(dialog).getByRole("button", { name: copy.acknowledge }));

    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    });
    expect(stored.get(storageKey)).toBe("1");
    unmount();

    // Same account stays suppressed on next mount.
    const { unmount: unmountSame } = render(
      <LocaleProvider routeLocale="en">
        <Us23x5NoticeDialog email={email} />
      </LocaleProvider>,
    );
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    unmountSame();

    // Different account on the same browser still sees the notice.
    render(
      <LocaleProvider routeLocale="en">
        <Us23x5NoticeDialog email="bob@example.com" />
      </LocaleProvider>,
    );
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
  });

  it("degrades gracefully when localStorage throws", async () => {
    Object.defineProperty(window, "localStorage", {
      configurable: true,
      value: {
        getItem: () => {
          throw new Error("storage blocked");
        },
        setItem: () => {
          throw new Error("storage blocked");
        },
      },
    });

    const user = userEvent.setup();
    render(
      <LocaleProvider routeLocale="en">
        <Us23x5NoticeDialog email={email} />
      </LocaleProvider>,
    );

    const dialog = await screen.findByRole("alertdialog");
    const copy = catalogs.en.us23x5Notice;

    await user.click(within(dialog).getByRole("checkbox", { name: copy.dontShowAgain }));
    await user.click(within(dialog).getByRole("button", { name: copy.acknowledge }));

    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    });
  });
});
