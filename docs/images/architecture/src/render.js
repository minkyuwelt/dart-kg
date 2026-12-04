const { chromium } = require('playwright');
const path = require('path');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1500, height: 1200 }, deviceScaleFactor: 2 });
  for (const f of ['1-overview','2-daily','3-ask','4-ops']) {
    await page.goto('file://' + path.resolve(f + '.html'));
    await page.evaluate(() => document.fonts.ready);
    await page.waitForTimeout(200);
    await page.locator('#canvas').screenshot({ path: f + '.png' });
    console.log('rendered', f);
  }
  await browser.close();
})();
