import { expect, test } from "@playwright/test";

test.describe("Nexa-AI Phase 0 Frontend Foundation", () => {
  test("renders overview and navigates to chat and admin routes", async ({
    page,
  }) => {
    await page.goto("/");

    await expect(
      page.getByRole("heading", { name: "Nexa-AI System Workspace" })
    ).toBeVisible();

    const primaryNav = page.getByRole("navigation", {
      name: "Primary navigation",
    });

    await primaryNav.getByRole("link", { name: "Chat Workspace" }).click();
    await expect(page).toHaveURL(/\/chat$/);
    await expect(
      page.getByRole("heading", { name: "Conversational Workspace" })
    ).toBeVisible();

    await primaryNav.getByRole("link", { name: "Admin Dashboard" }).click();
    await expect(page).toHaveURL(/\/admin$/);
    await expect(
      page.getByRole("heading", { name: "Administrative Dashboard" })
    ).toBeVisible();
  });
});
