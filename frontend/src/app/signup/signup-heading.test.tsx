import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { LocaleProvider } from "@/app/_components/locale-provider";
import { SignupHeading } from "./signup-heading";

describe("SignupHeading", () => {
  it("926 renders a link to /llms.txt on the signup page", () => {
    const { container } = render(
      <LocaleProvider routeLocale="en">
        <SignupHeading />
      </LocaleProvider>,
    );
    expect(container.querySelector('a[href="/llms.txt"]')).not.toBeNull();
  });
});
