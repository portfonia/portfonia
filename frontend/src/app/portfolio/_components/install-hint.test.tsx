import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
import { InstallHint } from "./install-hint";

const STORAGE_KEY = "portfonia:install-hint-dismissed";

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
      <InstallHint />
    </LocaleProvider>,
  );
}

describe("InstallHint (#943)", () => {
  beforeEach(() => {
    installMemoryStorage();
  });

  it("renders the four texts with coarse-pointer browser display-mode visibility classes", () => {
    const copy = catalogs.en.portfolio.installHint;
    const { container } = renderHint();

    expect(screen.getByText(copy.title)).toBeInTheDocument();
    expect(screen.getByText(copy.ios)).toBeInTheDocument();
    expect(screen.getByText(copy.android)).toBeInTheDocument();
    expect(screen.getByText(copy.signIn)).toBeInTheDocument();

    const block = container.firstElementChild as HTMLElement;
    expect(block).toHaveClass("hidden");
    expect(block.className).toContain("[@media(pointer:coarse)_and_(display-mode:browser)]:block");
  });

  it("removes the block and persists dismissal when Dismiss is clicked", async () => {
    const copy = catalogs.en.portfolio.installHint;
    const user = userEvent.setup();
    renderHint();

    await user.click(screen.getByRole("button", { name: copy.dismiss }));

    expect(screen.queryByText(copy.title)).not.toBeInTheDocument();
    expect(window.localStorage.getItem(STORAGE_KEY)).toBe("1");
  });

  it("renders nothing when the dismissal key is already set", () => {
    installMemoryStorage({ [STORAGE_KEY]: "1" });
    const { container } = renderHint();

    expect(container.firstElementChild).toBeNull();
  });
});
