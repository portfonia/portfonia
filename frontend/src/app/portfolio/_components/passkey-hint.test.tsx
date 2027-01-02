import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { listPasskeys } = vi.hoisted(() => ({
  listPasskeys: vi.fn(),
}));

vi.mock("@/lib/supabase/browser", () => ({
  createClient: () => ({ auth: { passkey: { list: listPasskeys } } }),
}));

import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
import { PasskeyHint } from "./passkey-hint";

const STORAGE_KEY = "portfonia:passkey-hint-dismissed";
const originalPkc = Object.getOwnPropertyDescriptor(window, "PublicKeyCredential");

function setPasskeySupport(supported: boolean) {
  if (supported) {
    Object.defineProperty(window, "PublicKeyCredential", {
      value: function PublicKeyCredential() {},
      configurable: true,
    });
  } else {
    Reflect.deleteProperty(window, "PublicKeyCredential");
  }
}

function installMemoryStorage(initial?: Record<string, string>) {
  const store = new Map<string, string>(Object.entries(initial ?? {}));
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

function renderHint() {
  return render(
    <LocaleProvider routeLocale="en">
      <PasskeyHint />
    </LocaleProvider>,
  );
}

describe("PasskeyHint (#999)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    installMemoryStorage();
    setPasskeySupport(true);
  });

  afterEach(() => {
    if (originalPkc) Object.defineProperty(window, "PublicKeyCredential", originalPkc);
    else Reflect.deleteProperty(window, "PublicKeyCredential");
  });

  it("shows for an empty passkey list, links to /profile#passkeys, and stays dismissed on remount", async () => {
    const copy = catalogs.en.portfolio.passkeyHint;
    listPasskeys.mockResolvedValue({ data: [], error: null });
    const user = userEvent.setup();
    const { unmount } = renderHint();

    expect(await screen.findByText(copy.title)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: copy.add })).toHaveAttribute("href", "/profile#passkeys");

    await user.click(screen.getByRole("button", { name: copy.dismiss }));
    expect(screen.queryByText(copy.title)).not.toBeInTheDocument();
    expect(window.localStorage.getItem(STORAGE_KEY)).toBe("1");

    unmount();
    listPasskeys.mockClear();
    const { container } = renderHint();
    expect(container.firstElementChild).toBeNull();
    expect(listPasskeys).not.toHaveBeenCalled();
  });

  it.each([
    {
      name: "a passkey exists",
      supported: true,
      setup: () => listPasskeys.mockResolvedValue({ data: [{ id: "pk-1" }], error: null }),
    },
    {
      name: "the list call returns an error",
      supported: true,
      setup: () => listPasskeys.mockResolvedValue({ data: null, error: new Error("fail") }),
    },
    {
      name: "the list call rejects",
      supported: true,
      setup: () => listPasskeys.mockRejectedValue(new Error("network")),
    },
    {
      name: "PublicKeyCredential is absent",
      supported: false,
      setup: () => listPasskeys.mockResolvedValue({ data: [], error: null }),
    },
  ])("stays hidden when $name", async ({ supported, setup }) => {
    setPasskeySupport(supported);
    setup();
    const { container } = renderHint();

    if (supported) {
      await waitFor(() => expect(listPasskeys).toHaveBeenCalledTimes(1));
      await act(async () => {
        await Promise.allSettled([listPasskeys.mock.results[0]?.value]);
      });
    } else {
      expect(listPasskeys).not.toHaveBeenCalled();
    }
    expect(container.firstElementChild).toBeNull();
  });
});
