import { expect, test } from "@playwright/test";

test("从桌面对话创建员工、切换草稿并管理真实会话", async ({
  page,
  request,
}) => {
  const create = async (path: string, data: object, space = "local") => {
    const response = await request.post("/api" + path, {
      data,
      headers: { "X-Workspace": space },
    });
    expect(response.ok()).toBeTruthy();
    return response.json();
  };
  const space = await create("/workspaces", { name: "桌面对话验收" });
  const model = await create(
    "/models",
    {
      name: "本机模型",
      model: "Qwen2.5-0.5B-Instruct",
      base_url: "http://127.0.0.1:8088/v1",
    },
    space.id,
  );
  const employee = await create(
    "/agents",
    { name: "记录员", connection: model.id },
    space.id,
  );
  await page.addInitScript(
    (id) => sessionStorage.setItem("desk.company", id),
    space.id,
  );
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "记录员", exact: true }),
  ).toBeVisible();
  await page
    .getByRole("textbox", { name: "消息", exact: true })
    .fill("只属于记录员的草稿");
  await page.getByRole("button", { name: "新建员工", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator("input, textarea, select")).toHaveCount(2);
  await dialog.getByLabel("名称").fill("编辑");
  await dialog.getByRole("button", { name: "创建", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "编辑", exact: true }),
  ).toBeVisible();
  const input = page.getByRole("textbox", { name: "消息", exact: true });
  await expect(input).toHaveValue("");
  await input.fill("把读书会时间写成一句话：周六下午两点。");
  const posted = page.waitForResponse(
    (r) =>
      r.request().method() === "POST" &&
      new URL(r.url()).pathname === "/api/runs",
  );
  await page.getByRole("button", { name: "发送", exact: true }).click();
  const run = await (await posted).json();
  expect(run.id).toBeTruthy();
  expect(run.auto_route).toBe(true);
  await page
    .locator(".rail-agents button")
    .filter({ hasText: "记录员" })
    .click();
  await expect(input).toHaveValue("只属于记录员的草稿");
  await expect.poll(async () => {
    const response = await request.get("/api/runs/" + run.id, {
      headers: { "X-Workspace": space.id },
    });
    return (await response.json()).status;
  }, { timeout: 45_000 }).toBe("success");
  const finished = await (await request.get("/api/runs/" + run.id, {
    headers: { "X-Workspace": space.id },
  })).json();
  expect(finished.calls).toBe(1);
  expect(finished.task_plan).toBeUndefined();
  await page.getByRole("button", { name: "会话历史" }).click();
  await dialog.getByRole("button", { name: "新会话" }).click();
  await page.getByRole("button", { name: "会话历史" }).click();
  page.once("dialog", (d) => d.accept("会议记录"));
  await dialog.getByRole("button", { name: "重命名" }).click();
  await expect(dialog.getByRole("button", { name: "会议记录" })).toBeVisible();
  page.once("dialog", (d) => d.dismiss());
  await dialog.getByRole("button", { name: "删除", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "会议记录" })).toBeVisible();
  page.once("dialog", (d) => d.accept());
  await dialog.getByRole("button", { name: "删除", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "会议记录" })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await page.goto("/#employees/" + employee.id);
  await expect(
    page.getByRole("heading", { name: "记录员", exact: true }),
  ).toBeVisible();
});

test("工作空间删除只需确认，仍可键盘取消", async ({ page, request }) => {
  const name = "待复查空间-" + Date.now();
  const res = await request.post("/api/workspaces", {
    data: { name },
  });
  const space = await res.json();
  await page.goto("/#spaces");
  const panel = page.locator(".space-management");
  await panel.getByRole("button", { name, exact: true }).click();
  await expect(panel.getByText("成果存储目录")).toBeVisible();
  await panel.getByRole("button", { name: "删除空间" }).click();
  const dialog = page.getByRole("dialog");
  const confirm = dialog.getByRole("button", { name: "确认删除", exact: true });
  await expect(dialog).toContainText(name);
  await expect(dialog).toContainText("将移除");
  await expect(dialog.getByRole("textbox")).toHaveCount(0);
  await expect(confirm).toBeEnabled();
  await expect(dialog.getByRole("checkbox")).not.toBeChecked();
  await dialog.getByRole("checkbox").check();
  await expect(confirm).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  expect(
    (await request.get("/api/workspaces/" + space.id + "/impact")).ok(),
  ).toBeTruthy();
  await panel.getByRole("button", { name: "删除空间" }).click();
  await confirm.click();
  await expect(dialog).toHaveCount(0);
  await expect(panel.getByRole("button", { name, exact: true })).toHaveCount(0);
});

test("实际切换、关闭、归档及恢复空间，设置模型与外观", async ({
  page,
  request,
}) => {
  const name = "生命周期-" + Date.now();
  const space = await (
    await request.post("/api/workspaces", { data: { name } })
  ).json();
  await page.goto("/#spaces");
  await page.getByRole("button", { name, exact: true }).click();
  await page.getByRole("button", { name: "切换至此空间" }).click();
  await expect(page.locator(".rail-space")).toContainText(name);
  await page.locator(".rail-space").click();
  await page.getByRole("button", { name: "关闭当前空间" }).click();
  await expect(page.locator(".rail-space")).toContainText("本地工作空间");
  await page.goto("/#spaces");
  await page.getByRole("button", { name, exact: true }).click();
  await page.getByRole("button", { name: "归档", exact: true }).click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "确认", exact: true })
    .click();
  await page.getByRole("button", { name, exact: true }).click();
  await page.getByRole("button", { name: "恢复", exact: true }).click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "确认", exact: true })
    .click();
  await expect
    .poll(async () =>
      (await (await request.get("/api/workspaces")).json()).some(
        (r: { id: string }) => r.id === space.id,
      ),
    )
    .toBe(true);
  await page.goto("/#appearance");
  await page.getByLabel("主题").selectOption("dark");
  await page.reload();
  await expect(page.locator(".desktop-shell")).toHaveAttribute(
    "data-theme",
    "dark",
  );
  const rail = page.getByRole("separator", { name: "调整员工栏宽度" });
  const previous = Number(await rail.getAttribute("aria-valuenow"));
  await rail.press("ArrowRight");
  await expect(rail).toHaveAttribute("aria-valuenow", String(previous + 8));
  const modelName = "发现模型验收-" + Date.now();
  const configured = await request.post("/api/models", {
    data: {
      name: modelName,
      model: "discovery-test-placeholder",
      base_url: "http://127.0.0.1:8088/v1",
    },
  });
  expect(configured.ok()).toBeTruthy();
  await page.goto("/#models");
  await page.getByRole("button", { name: new RegExp(modelName) }).click();
  await page.getByRole("button", { name: "发现模型", exact: true }).click();
  await expect(
    page.getByRole("combobox", { name: "模型名称" }).locator('option[value="id:Qwen2.5-0.5B-Instruct"]'),
  ).toHaveCount(1);
});
