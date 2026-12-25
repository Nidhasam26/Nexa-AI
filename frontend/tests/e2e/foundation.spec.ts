import { expect, test } from "@playwright/test";

test.describe("Nexa-AI Unified Workspace Navigation", () => {
  test("renders minimal assistant primary navigation and preserves dedicated routes", async ({
    page,
  }) => {
    await page.goto("/");

    await expect(page.getByTestId("dashboard-overview")).toBeVisible();
    await expect(
      page.getByRole("heading", {
        name: /One intelligent assistant backed by structured knowledge/i,
      })
    ).toBeVisible();

    const primaryNav = page.getByRole("navigation", {
      name: "Primary navigation",
    });

    await expect(primaryNav.getByRole("link", { name: "Chat" })).toBeVisible();
    await expect(primaryNav.getByRole("link")).toHaveCount(1);

    await primaryNav.getByRole("link", { name: "Chat" }).click();
    await expect(page).toHaveURL(/\/chat$/);
    await expect(
      page.getByRole("heading", { name: "Conversational Workspace" })
    ).toBeVisible();

    await page.goto("/activity");
    await expect(page).toHaveURL(/\/activity$/);
    await expect(
      page.getByRole("heading", { name: "Activity & History" })
    ).toBeVisible();

    await page.goto("/admin");
    await expect(page).toHaveURL(/\/admin$/);
    await expect(
      page.getByRole("heading", { name: "Administrative Dashboard" })
    ).toBeVisible();

    await page.goto("/account");
    await expect(page).toHaveURL(/\/account$/);
    await expect(
      page.getByRole("heading", { name: "Account & Settings" })
    ).toBeVisible();
    await expect(page.getByTestId("settings-workspace-section")).toHaveCount(0);
    await expect(page.getByTestId("settings-admin-section")).toHaveCount(0);
  });
});
