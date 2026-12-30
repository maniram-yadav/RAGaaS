import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import DashboardPage from "../../app/(portal)/dashboard/page";

// The layout and its session guard are covered by tests/features/auth/session-flow.test.tsx.
describe("(portal) route group", () => {
  it("renders the dashboard shell with empty-state stat cards and document table", () => {
    render(<DashboardPage />);
    expect(screen.getByRole("heading", { name: /Dashboard/i })).toBeInTheDocument();
    expect(screen.getByText(/No documents uploaded yet\./i)).toBeInTheDocument();
  });
});
