/** Library exports and Zotero (plan task 37), on mocked API responses. */
import { expect, test } from "@playwright/test";

const item = {
  radar_id: "lab",
  radar_title: "Lab",
  paper_id: "cp_1",
  saved_at: "2026-12-10T00:00:00Z",
  paper: { title: "Antigenic maps", authors: ["Ana Silva"], venue: "Virus Evolution", earliest_public_date: "2026-11-03", doi: "10.5555/p_1" },
};

test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/health", (r) => r.fulfill({ json: { status: "ok" } }));
  await page.route("**/api/v1/library", (r) => r.fulfill({ json: [item] }));
});

test("saved papers export as citation files and go to Zotero", async ({ page }) => {
  let posts = 0;
  await page.route("**/api/v1/integrations/zotero", (r) => r.fulfill({ json: { configured: true, library: "users/42" } }));
  await page.route("**/api/v1/library/zotero", (r) => {
    posts += 1;
    const first = posts === 1;
    return r.fulfill({
      json: { library: "users/42", created: first ? ["cp_1"] : [], added_to_collection: [], already_there: first ? [] : ["cp_1"], failed: [] },
    });
  });
  await page.goto("/library");
  for (const [label, format] of [["BibTeX", "bibtex"], ["RIS", "ris"], ["CSL-JSON", "csl"]]) {
    await expect(page.getByRole("link", { name: label, exact: true })).toHaveAttribute("href", `/api/v1/library/citations?format=${format}`);
  }
  await page.getByRole("button", { name: "Send to Zotero" }).click();
  await expect(page.getByTestId("zotero-result")).toContainText("1 added, 0 already there");
  await page.getByRole("button", { name: "Send to Zotero" }).click();
  await expect(page.getByTestId("zotero-result")).toContainText("0 added, 1 already there");
});

test("no Zotero button when the server has no key, and a failure is shown", async ({ page }) => {
  let configured = false;
  await page.route("**/api/v1/integrations/zotero", (r) => r.fulfill({ json: { configured } }));
  await page.route("**/api/v1/library/zotero", (r) => r.fulfill({ status: 502, json: { detail: "Zotero refused access to users/42" } }));
  await page.goto("/library");
  await expect(page.getByRole("link", { name: "BibTeX" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Send to Zotero" })).toHaveCount(0);
  configured = true;
  await page.reload();
  await page.getByRole("button", { name: "Send to Zotero" }).click();
  await expect(page.getByText("Zotero refused access to users/42")).toBeVisible();
});
