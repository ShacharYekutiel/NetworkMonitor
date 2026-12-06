import { expect, test, type Locator, type Page } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import {
  Api,
  HTTP_TARGET_URL,
  MIN_INTERVAL,
  SCREENSHOT_DIR,
  apiAs,
  defaultGroupId,
  loginViaApi,
  shot,
  uid,
} from "../lib/helpers";
import { horizontalOverflow } from "../lib/lab";
import { T, setLang } from "../lib/lab2b2";
import { featureOn, raw } from "../lib/lab2b3";

// [1.8.1] 116 — owner test round: at 390 px on Logs the Ingest status popover (top bar) opened at
// left -166 px, its left side off screen. The shared kit Popover now keeps every card inside the
// viewport (aligned to the button's end edge, shifted back when that would leave the screen, never
// wider than the viewport less a margin), in LTR and RTL. Checked on both kit Popover users:
// Logs -> Ingest status, Events -> severity mapping, at 390 and 1280 px, English and Hebrew.
// Second round (fe181): at 390 px the severity mapping table (460 px wide) scrolled sideways inside
// the 327 px card and cut its Severity / Default columns: below the sm breakpoint it is a stacked
// list now, nothing in the card is wider than the card. Home's problem rows squeezed the device and
// sensor names to 0-4 px (the trailing tag, time and buttons kept their width): the row wraps there
// now. The "Showing 20 of N" row wraps instead of an ellipsis, and "device tree" / "Events page" in
// it are links (the tree opens the menu on Inventory, the Events link navigates).
test.describe.configure({ mode: "default" });

let admin: Api;
let sevWasOn = false;
let deviceId = 0;
const DEVICE = uid("qa-narrow-core-switch");
const port = new URL(HTTP_TARGET_URL).port;
// at 390 px the owner's combinations: English dark, Hebrew light
const THEME = { en: "dark", he: "light" } as const;

test.beforeAll(async () => {
  admin = await apiAs();
  await featureOn(admin, "syslog");
  sevWasOn = !!(await admin.get("/api/settings/public")).features
    .alert_severity;
  const r = await raw(admin, "PUT", "/api/settings", {
    feature_alert_severity_enabled: true,
  });
  expect(r.status, r.text).toBe(200);
});

test.afterAll(async () => {
  if (deviceId) await raw(admin, "DELETE", `/api/devices/${deviceId}`);
  if (!sevWasOn)
    await raw(admin, "PUT", "/api/settings", {
      feature_alert_severity_enabled: false,
    });
  await raw(admin, "PATCH", "/api/auth/me", { language: "en" });
});

const EDGE = 8;

/** A viewport shot with `el` scrolled into view (the page scrolls inside the shell, not the
 * document); with `element`, also the element on its own (a card taller than the viewport). */
async function shotAt(
  page: Page,
  el: Locator,
  name: string,
  {
    block = "start",
    element = false,
  }: { block?: ScrollLogicalPosition; element?: boolean } = {},
) {
  await el.evaluate(
    (n, b) => n.scrollIntoView({ block: b, behavior: "instant" }),
    block,
  );
  await page.waitForTimeout(300);
  await shot(page, name);
  if (!element) return;
  mkdirSync(SCREENSHOT_DIR, { recursive: true });
  await el.screenshot({ path: join(SCREENSHOT_DIR, `${name}-element.png`) });
}

async function checkPanel(
  page: Page,
  testId: string,
  label: string,
  opts: { contentFits?: boolean } = {},
) {
  const panel = page.getByTestId(testId);
  await expect(panel).toBeVisible();
  // the open animation scales the card; measure once it settled
  await page.waitForTimeout(400);
  await shotAt(page, panel, `116-${label}`, { element: true });
  const m = await panel.evaluate((el) => {
    const r = el.getBoundingClientRect();
    return {
      left: r.left,
      right: r.right,
      vw: document.documentElement.clientWidth,
    };
  });
  expect(m.left, `${label}: panel left ${m.left}`).toBeGreaterThanOrEqual(
    EDGE - 1,
  );
  expect(
    m.right,
    `${label}: panel right ${m.right} (viewport ${m.vw})`,
  ).toBeLessThanOrEqual(m.vw - EDGE + 1);
  if (opts.contentFits) {
    // nothing in the card is wider than the card or sticks out of it, and nothing in it scrolls
    // sideways (the table used to be 460 px in a 327 px card, with its own scrollbar)
    const bad = await panel.evaluate((card) => {
      const c = card.getBoundingClientRect();
      const out: string[] = [];
      for (const el of Array.from(card.querySelectorAll<HTMLElement>("*"))) {
        const r = el.getBoundingClientRect();
        if (!r.width) continue;
        const name = `${el.tagName.toLowerCase()}${el.dataset.testid ? `[${el.dataset.testid}]` : ""}`;
        if (r.width > c.width + 0.5) out.push(`${name} ${r.width}px wide`);
        else if (r.left < c.left - 0.5 || r.right > c.right + 0.5)
          out.push(`${name} ${r.left}-${r.right} outside ${c.left}-${c.right}`);
        if (
          el.scrollWidth > el.clientWidth + 1 &&
          getComputedStyle(el).overflowX !== "visible"
        )
          out.push(
            `${name} scrolls sideways (${el.scrollWidth} > ${el.clientWidth})`,
          );
      }
      return out;
    });
    expect(bad, `${label}: content of the card`).toEqual([]);
    // the stacked list is taller than a phone screen: the page scrolls to its last row
    await panel.evaluate((n) =>
      n.scrollIntoView({ block: "end", behavior: "instant" }),
    );
    await page.waitForTimeout(300);
    const last = page.getByTestId("severity-mapping-row").last();
    const hit = await last.evaluate((row) => {
      const r = row.getBoundingClientRect();
      const at = document.elementFromPoint(
        r.left + r.width / 2,
        r.top + r.height / 2,
      );
      return {
        bottom: r.bottom,
        vh: window.innerHeight,
        inside: !!at && row.contains(at),
      };
    });
    expect(hit.bottom, `${label}: last row reachable`).toBeLessThanOrEqual(
      hit.vh + 1,
    );
    expect(hit.inside, `${label}: last row not covered`).toBe(true);
    await shot(page, `116-${label}-end`);
  }
  const o = await horizontalOverflow(page);
  expect(o.scrollWidth, `${label}: page scrolls sideways`).toBeLessThanOrEqual(
    o.clientWidth,
  );
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
}

for (const lang of ["en", "he"] as const) {
  for (const width of [390, 1280]) {
    test(`popovers stay inside the viewport (${lang}, ${width} px)`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 844 });
      if (width === 390) await page.emulateMedia({ colorScheme: THEME[lang] });
      await loginViaApi(page, undefined, "/logs");
      await setLang(page, lang);

      // Logs: the Ingest status card from the page header
      const ingestBtn = page.getByRole("button", {
        name: new RegExp(`^${T("ingest.title", {}, lang)}:`),
      });
      await expect(ingestBtn).toBeVisible();
      await ingestBtn.click();
      await checkPanel(page, "ingest-line", `ingest-${lang}-${width}`);

      // Events: the severity mapping card; its table fits in it at any width
      await page.goto("/events");
      const sevBar = page.getByTestId("event-severity-bar");
      await expect(sevBar).toBeVisible();
      await sevBar
        .getByRole("button", {
          name: T("severity.mapping.view", {}, lang),
          exact: true,
        })
        .click();
      await expect(page.getByTestId("severity-mapping-row")).toHaveCount(7);
      await checkPanel(
        page,
        "severity-mapping-popover",
        `severity-${lang}-${width}${width === 390 ? `-${THEME[lang]}` : ""}`,
        { contentFits: true },
      );

      if (lang === "he") await setLang(page, "en");
    });
  }
}

test.describe("Home problem list at phone width", () => {
  test.beforeAll(async () => {
    test.setTimeout(180_000);
    const d = await admin.post("/api/devices", {
      group_id: await defaultGroupId(admin),
      name: DEVICE,
      host: "127.0.0.1",
      auto_sensors: [],
      alert_grouping: { grouping: "off" },
    });
    deviceId = d.id;
    // more problems than the 20 Home lists, so the "Showing 20 of N" row is there
    for (let i = 1; i <= 22; i++)
      await admin.post("/api/sensors", {
        device_id: deviceId,
        name: `HTTP keyword check ${String(i).padStart(2, "0")}`,
        type: "http",
        interval_s: MIN_INTERVAL,
        impact: "critical",
        config: {
          url: `http://{host}:${port}/`,
          keyword: "qa-narrow-never-present",
        },
      });
    await expect
      .poll(
        async () =>
          (
            await admin.get(`/api/sensors?device_id=${deviceId}&page_size=100`)
          ).items.filter((s: { status: string }) => s.status === "down").length,
        { timeout: 120_000, intervals: [1000, 2000, 3000] },
      )
      .toBe(22);
  });

  for (const lang of ["en", "he"] as const) {
    test(`names readable, "showing" row wraps, its links work (${lang}, 390 px, ${THEME[lang]})`, async ({
      page,
    }) => {
      await page.setViewportSize({ width: 390, height: 844 });
      await page.emulateMedia({ colorScheme: THEME[lang] });
      await loginViaApi(page, undefined, "/");
      await setLang(page, lang);
      const more = page.getByTestId("problems-more");
      await expect(more).toBeVisible({ timeout: 30_000 });
      await expect(page.getByTestId("problem-row").first()).toBeVisible();
      const name = `116-home-${lang}-390-${THEME[lang]}`;
      await shotAt(page, page.locator("#nm-problems"), `${name}-problems`);
      await shotAt(page, more, `${name}-showing`, { block: "center" });

      // every row: the device and sensor names and the message have a readable width (they were
      // 0-4 px and 25 px), or their whole text when it is shorter than that
      const rows = await page.getByTestId("problem-row").evaluateAll((lis) =>
        lis.map((li) => {
          const links = Array.from(li.querySelectorAll("a"));
          const dev = links.find((a) =>
            a.getAttribute("href")?.startsWith("/devices/"),
          )!;
          const sen = links.find((a) =>
            a.getAttribute("href")?.startsWith("/sensors/"),
          )!;
          const msg = li.querySelector<HTMLElement>(
            '[data-testid="problem-message"]',
          );
          const w = (el: HTMLElement | null | undefined) => ({
            w: el ? el.getBoundingClientRect().width : -1,
            full: el ? el.scrollWidth : -1,
            text: el?.textContent ?? "",
          });
          return { dev: w(dev), sen: w(sen), msg: w(msg) };
        }),
      );
      expect(rows.length).toBe(20);
      for (const [i, r] of rows.entries())
        for (const [k, min] of [
          ["dev", 120],
          ["sen", 120],
          ["msg", 150],
        ] as const)
          expect(
            r[k].w,
            `row ${i} ${k} "${r[k].text}": ${r[k].w}px (text ${r[k].full}px)`,
          ).toBeGreaterThanOrEqual(Math.min(min, r[k].full) - 1);
      const o = await horizontalOverflow(page);
      expect(o.scrollWidth, "page scrolls sideways").toBeLessThanOrEqual(
        o.clientWidth,
      );

      // the "Showing 20 of N" row wraps: no text in it is cut
      const cut = await more.evaluate((li) =>
        Array.from(li.querySelectorAll<HTMLElement>("*"))
          .filter(
            (el) => el.scrollWidth > el.clientWidth + 1 && el.clientWidth > 0,
          )
          .map(
            (el) =>
              `${el.tagName} "${el.textContent}" ${el.scrollWidth}>${el.clientWidth}`,
          ),
      );
      expect(cut, "cut text in the showing row").toEqual([]);
      await expect(more).toContainText(
        T("home.problemsShown", { shown: 20, total: "" }, lang).trim(),
      );

      // its "device tree" link opens the menu on Inventory; "Events page" goes to Events
      await more.getByTestId("problems-more-tree").click();
      const menu = page.locator("#nm-menu");
      await expect(menu).toHaveAttribute("data-open", "true");
      await expect(menu.getByRole("tab").nth(1)).toHaveAttribute(
        "aria-selected",
        "true",
      );
      await expect(
        menu.locator(`a[href="/devices/${deviceId}"]`),
      ).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(menu).not.toHaveAttribute("data-open", "true");
      await more.getByTestId("problems-more-events").click();
      await expect(page).toHaveURL(/\/events$/);
      await expect(page.getByTestId("event-severity-bar")).toBeVisible();

      if (lang === "he") await setLang(page, "en");
    });
  }
});
