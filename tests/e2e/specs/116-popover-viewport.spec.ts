import { expect, test, type Page } from "@playwright/test";
import { Api, apiAs, loginViaApi, shot } from "../lib/helpers";
import { horizontalOverflow } from "../lib/lab";
import { T, setLang } from "../lib/lab2b2";
import { featureOn, raw } from "../lib/lab2b3";

// [1.8.1] 116 — owner test round: at 390 px on Logs the Ingest status popover (top bar) opened at
// left -166 px, its left side off screen. The shared kit Popover now keeps every card inside the
// viewport (aligned to the button's end edge, shifted back when that would leave the screen, never
// wider than the viewport less a margin), in LTR and RTL. Checked on both kit Popover users:
// Logs -> Ingest status, Events -> severity mapping, at 390 and 1280 px, English and Hebrew.
test.describe.configure({ mode: "default" });

let admin: Api;
let sevWasOn = false;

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
  if (!sevWasOn)
    await raw(admin, "PUT", "/api/settings", {
      feature_alert_severity_enabled: false,
    });
});

const EDGE = 8;

async function checkPanel(page: Page, testId: string, label: string) {
  const panel = page.getByTestId(testId);
  await expect(panel).toBeVisible();
  // the open animation scales the card; measure once it settled
  await page.waitForTimeout(400);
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
  const o = await horizontalOverflow(page);
  expect(o.scrollWidth, `${label}: page scrolls sideways`).toBeLessThanOrEqual(
    o.clientWidth,
  );
  await shot(page, `116-${label}`);
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
}

for (const lang of ["en", "he"] as const) {
  for (const width of [390, 1280]) {
    test(`popovers stay inside the viewport (${lang}, ${width} px)`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 844 });
      await loginViaApi(page, undefined, "/logs");
      await setLang(page, lang);

      // Logs: the Ingest status card from the page header
      const ingestBtn = page.getByRole("button", {
        name: new RegExp(`^${T("ingest.title", {}, lang)}:`),
      });
      await expect(ingestBtn).toBeVisible();
      await ingestBtn.click();
      await checkPanel(page, "ingest-line", `ingest-${lang}-${width}`);

      // Events: the severity mapping card
      await page.goto("/events");
      const sevBar = page.getByTestId("event-severity-bar");
      await expect(sevBar).toBeVisible();
      await sevBar
        .getByRole("button", {
          name: T("severity.mapping.view", {}, lang),
          exact: true,
        })
        .click();
      await checkPanel(
        page,
        "severity-mapping-popover",
        `severity-${lang}-${width}`,
      );

      if (lang === "he") await setLang(page, "en");
    });
  }
}
