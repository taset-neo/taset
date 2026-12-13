// Run after npm ci --prefix e2e. Browser and workspace are isolated synthetic fixtures.
import { chromium } from "../../e2e/node_modules/playwright/index.mjs";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { once } from "node:events";
import assert from "node:assert/strict";
const root = await mkdtemp(join(tmpdir(), "taset-ui-"));
const proc = spawn(
  process.env.TASET_BIN || "taset",
  ["--home", root, "review"],
  { stdio: ["ignore", "pipe", "inherit"] },
);
let browser;
try {
  const [line] = await once(proc.stdout, "data");
  const url = line
    .toString()
    .trim()
    .replace(/^Open /, "");
  browser = await chromium.launch({
    headless: true,
    ...(process.env.CHROME_BIN
      ? { executablePath: process.env.CHROME_BIN }
      : {}),
  });
  const page = await browser.newPage();
  page.setDefaultTimeout(8000);
  await page.goto(url);
  await page.getByLabel("Source title").fill("Synthetic issue");
  await page.getByLabel("Text", { exact: true }).fill("Atlas closes Tuesday");
  await page.getByRole("button", { name: "Save source" }).click();
  await page.getByText("Synthetic issue", { exact: true }).waitFor();
  await page.getByLabel("Search workspace memory").fill("Atlas");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.locator("#results").getByText("Atlas closes Tuesday").waitFor();
  await page.getByRole("button", { name: "Prepare cited brief" }).click();
  await page.getByRole("button", { name: "Approve and create file" }).waitFor();
  const target = (await page.locator("#detail p").nth(1).innerText()).slice(7);
  await assert.rejects(readFile(target));
  await page.getByRole("button", { name: "Approve and create file" }).click();
  await page.locator("#detail").getByText("applied", { exact: true }).waitFor();
  assert.match(await readFile(target, "utf8"), /Atlas closes Tuesday/);
  await page.getByRole("button", { name: "Preview withdrawal" }).click();
  await page.getByRole("button", { name: "Approve withdrawal" }).click();
  await page.locator("#detail").getByText("applied", { exact: true }).waitFor();
  await assert.rejects(readFile(target));
  await page
    .locator("#upload input[type=file]")
    .setInputFiles({
      name: "release-notes.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("Cobalt closes Friday"),
    });
  await page.getByRole("button", { name: "Import selected file" }).click();
  await page.locator("#inventory").getByText("release-notes.txt").waitFor();
  await page.reload();
  await page.locator("#inventory").getByText("release-notes.txt").waitFor();
  console.log(
    "Browser passed: note and file import, search, approval, withdrawal, authenticated reload.",
  );
} finally {
  await browser?.close();
  proc.kill();
  await rm(root, { recursive: true, force: true });
}
