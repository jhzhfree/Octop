import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { request } = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock("../../../api/request", () => ({
  request,
  captureAuthSession: () => ({ token: "admin-session", generation: 1 }),
  isCurrentAuthSession: () => true,
}));

import WorkloadsPanel from "./WorkloadsPanel";

describe("WorkloadsPanel", () => {
  beforeEach(() => request.mockReset());

  it("shows the server setup state without requesting enrollments", async () => {
    request.mockResolvedValue({ enabled: false });
    render(<WorkloadsPanel />);
    expect(await screen.findByText("adminWorkload.disabled")).toBeVisible();
    expect(request).toHaveBeenCalledTimes(1);
  });

  it("lists issued client IDs and their current status", async () => {
    request
      .mockResolvedValueOnce({ enabled: true })
      .mockResolvedValueOnce([
        {
          agent_id: "procurement",
          audience: "https://mcp.example/mcp/acme/procurement/legacy",
          client_id: "enrolled-client",
          status: "active",
        },
      ])
      .mockResolvedValueOnce([
        { agent_id: "procurement", name: "Procurement" },
      ]);

    render(<WorkloadsPanel />);
    expect(await screen.findByText("enrolled-client")).toBeVisible();
    expect(screen.getByText("adminWorkload.statuses.active")).toBeVisible();
    expect(
      screen.queryByText("adminWorkload.ticketTitle"),
    ).not.toBeInTheDocument();
  });
});
