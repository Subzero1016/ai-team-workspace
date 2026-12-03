import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(id => sessionStorage.setItem("desk.company", id), process.env.TEST_WORKSPACE!);
});

test("驾驶舱指标跳转到对应筛选，员工名册可切换视图和筛选", async ({ page }) => {
  await page.goto("/#overview");
  await page.getByText("运行诊断",{exact:true}).click();
  await page.getByRole("button", {name: /^异常任务/}).press("Enter");
  await expect(page.getByLabel("任务状态")).toHaveValue("failed");
  await page.getByLabel("搜索任务").fill("未匹配-" + Date.now());
  await expect(page.getByText("没有任务记录。")).toBeVisible();
  await page.goto("/#overview");
  await page.getByRole("button", {name:/团队员工/}).first().press("Enter");
  await page.getByRole("button", {name:"列表", exact:true}).click();
  await expect(page.locator(".roster")).toHaveClass(/roster-list/);
  await page.getByLabel("状态过滤").selectOption("待命");
  await page.getByLabel("搜索员工").fill("未匹配-" + Date.now());
  await expect(page.getByText("没有符合条件的员工")).toBeVisible();
});

test("指标读取中及请求失败时保留状态，手机可收起和展开任务检查器", async ({ page }) => {
  let release!: () => void;
  const pending = new Promise<void>(done => {release=done;});
  await page.route("**/api/operations", async route => {
    await pending;
    await route.fulfill({status:503, contentType:"application/json",body:JSON.stringify({detail:"演练"})});
  });
  await page.goto("/");
  await page.getByText("运行诊断",{exact:true}).click();
  const worker = page.getByRole("button", {name: /Worker ·/});
  await expect(worker).toContainText("…");
  release();
  await expect(page.getByRole("alert").filter({hasText:"运行指标暂时无法读取"})).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  await page.goto("/#tasks");
  const inspector = page.locator(".inspector");
  await expect(inspector.getByRole("button",{name:"展开检查器"})).toHaveAttribute("aria-expanded","false");
  await expect(inspector.getByRole("button",{name:"用量"})).toHaveCount(0);
  await inspector.getByRole("button",{name:"展开检查器"}).press("Enter");
  await expect(inspector.getByRole("button",{name:"用量"})).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
});
