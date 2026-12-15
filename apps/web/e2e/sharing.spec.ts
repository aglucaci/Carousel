/**
 * Sharing a radar and leaving it (plan task 38), against the real API: two people sign in with their tokens, the owner
 * shares, feedback carries names, and after leaving the radar is gone. Runs last (see playwright.config.ts), because
 * from here on the server has users and every request needs a token.
 */
import { execFileSync } from "node:child_process";
import { expect, test, type Page } from "@playwright/test";

test.skip(!process.env.CAROUSEL_E2E_DATABASE_URL || !!process.env.CAROUSEL_E2E_BASE_URL, "needs the stack this config starts");

async function signIn(page: Page, token: string) {
  await page.goto("/");
  await page.getByLabel("Your token").fill(token);
  await page.getByRole("button", { name: "Sign in" }).click();
}

test("the owner shares a radar, feedback carries names, and a member can leave", async ({ browser }) => {
  const out = execFileSync(process.env.CAROUSEL_PYTHON ?? "python", ["-W", "ignore", "e2e/make_shared_radar.py"], { encoding: "utf8" });
  const tokens = JSON.parse(out.trim().split("\n").at(-1)!) as { ana: string; ben: string };
  const ana = await (await browser.newContext()).newPage();
  const ben = await (await browser.newContext()).newPage();

  // ---- signing in ----
  await signIn(ben, "carousel_wrong");
  await expect(ben.getByText("That token isn't valid, or was revoked.")).toBeVisible();
  await signIn(ben, tokens.ben);
  await expect(ben.getByText("No radars yet")).toBeVisible(); // private by default: Ben sees nothing of Ana's
  const [cookie] = await ben.context().cookies();
  expect([cookie.httpOnly, cookie.sameSite]).toEqual([true, "Strict"]);
  await ben.goto("/radars/escape");
  await expect(ben.getByText("not found: radar 'escape'")).toBeVisible();
  await signIn(ana, tokens.ana);

  // ---- sharing: as a viewer, then an editor ----
  await ana.goto("/radars/escape");
  await ana.getByLabel("Share with (user ID)").fill("ben");
  await ana.getByRole("button", { name: "Share", exact: true }).click();
  await expect(ana.getByTestId("member")).toHaveCount(2);
  await ben.goto("/?radar=escape");
  const card = (p: Page) => p.getByTestId("paper-card").first();
  await expect(card(ben)).toBeVisible();
  await expect(ben.getByRole("button", { name: "Save", exact: true })).toHaveCount(0);
  await ben.goto("/radars/escape");
  await expect(ben.getByText("You are a viewer of this radar")).toBeVisible();
  await expect(ben.getByRole("button", { name: "Run scan now" })).toHaveCount(0);
  await ana.getByLabel("Role of Ben").selectOption("editor");
  await expect(ana.getByLabel("Role of Ben")).toHaveValue("editor");

  // ---- feedback is each person's own, with names ----
  await ben.goto("/?radar=escape");
  await card(ben).getByRole("button", { name: "Save", exact: true }).click();
  await expect(card(ben).getByRole("button", { name: "Saved" })).toBeVisible();
  await ana.goto("/?radar=escape");
  await expect(card(ana).getByTestId("members-feedback")).toHaveText("Saved by Ben.");
  await expect(card(ana).getByRole("button", { name: "Save", exact: true })).toBeVisible();
  await ana.goto("/library");
  await expect(ana.getByTestId("library-item")).toContainText("by Ben");
  await expect(ana.getByRole("button", { name: "Remove" })).toHaveCount(0); // it is Ben's save

  // ---- leaving, and signing out ----
  await ana.goto("/radars/escape");
  await ana.getByRole("button", { name: "Leave…" }).click();
  await ana.getByRole("button", { name: "Leave this radar" }).click();
  await expect(ana.getByText("a radar needs an owner")).toBeVisible();
  await ben.goto("/radars/escape");
  await ben.getByRole("button", { name: "Leave…" }).click();
  await ben.getByRole("button", { name: "Leave this radar" }).click();
  await expect(ben.getByText("No radars yet")).toBeVisible();
  await ana.goto("/library");
  await expect(ana.getByText("Nothing saved yet")).toBeVisible();
  await ben.getByRole("button", { name: "Sign out" }).click();
  await expect(ben.getByLabel("Your token")).toBeVisible();
});
