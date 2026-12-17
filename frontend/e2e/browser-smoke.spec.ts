import { expect, test } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('oj-setup-completed', '1');
    localStorage.setItem('openjarvis-optin-seen', 'true');
    localStorage.setItem('openjarvis-analytics-choice-seen', 'true');
    localStorage.setItem(
      'openjarvis-settings',
      JSON.stringify({
        theme: 'system',
        apiUrl: '',
        apiKey: '',
        fontSize: 'default',
        defaultModel: 'qwen3.5:4b',
        defaultAgent: '',
        temperature: 0.7,
        maxTokens: 4096,
        speechEnabled: false,
        voiceOutputEnabled: false,
        voiceAutoplay: false,
        timeZone: '',
      }),
    );
  });
});

test('desktop chat, routes, and Hebrew reply', async ({ page, request }, testInfo) => {
  test.skip(testInfo.project.name !== 'chromium-desktop');

  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  page.on('pageerror', (error) => pageErrors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') {
      consoleErrors.push(message.text());
    }
  });

  await page.goto('/chat');
  await expect(page.locator('textarea, [contenteditable="true"]').last()).toBeVisible();

  let hasLocalModel = false;
  try {
    const tags = await request.get('http://127.0.0.1:11434/api/tags');
    if (tags.ok()) {
      const payload = await tags.json();
      hasLocalModel = Array.isArray(payload.models) && payload.models.length > 0;
    }
  } catch {
    hasLocalModel = false;
  }

  if (hasLocalModel) {
    const input = page.locator('textarea, [contenteditable="true"]').last();
    await input.fill('ענה בקצרה בעברית: כמה זה 2+2?');
    await input.press('Enter');
    await expect(page.getByText('Generating', { exact: false })).toBeVisible({ timeout: 5_000 }).catch(() => undefined);
    await expect(page.locator('body')).not.toContainText('Generating', { timeout: 60_000 });
    await expect(page.locator('body')).toContainText('4');
  }

  for (const route of ['/dashboard', '/settings', '/agents', '/logs']) {
    await page.goto(route);
    await expect(page.locator('body')).not.toBeEmpty();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth >
        document.documentElement.clientWidth + 1,
    );
    expect(overflow).toBe(false);
  }

  await page.goto('/chat');
  await page.screenshot({
    path: '../docs/delivery/assets/browser-qa/playwright-desktop-chat.png',
    fullPage: true,
  });

  expect(pageErrors).toEqual([]);
  expect(consoleErrors.filter((text) =>
    !text.includes('401') &&
    !text.includes('403') &&
    !text.includes('Content Security Policy')
  )).toEqual([]);
});

test('mobile chat and dashboard have no overflow', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'chromium-mobile');

  for (const route of ['/chat', '/dashboard']) {
    await page.goto(route);
    await expect(page.locator('body')).not.toBeEmpty();
    const layout = await page.evaluate(
      () => ({
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
      }),
    );
    expect(layout.scrollWidth).toBeLessThanOrEqual(layout.clientWidth + 1);
  }

  await page.goto('/chat');
  await expect(page.locator('textarea, [contenteditable="true"]').last()).toBeVisible();
  await page.screenshot({
    path: '../docs/delivery/assets/browser-qa/playwright-mobile-chat.png',
    fullPage: true,
  });
});
