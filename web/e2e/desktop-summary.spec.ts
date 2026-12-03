import { expect, test } from "@playwright/test";

const workspace = process.env.TEST_WORKSPACE!;
const headers = { "X-Workspace": workspace };

test.beforeEach(async ({page}) => {
  await page.addInitScript(id => sessionStorage.setItem("desk.company", id), workspace);
});

test("首页摘要沿用实际指标，键盘打开对应目录、执行列表和审批列表", async ({page, request}) => {
  const read = async (path: string) => (await request.get("/api" + path, {headers})).json();
  const agents = await read("/agents");
  const summary = page.getByRole("group", {name:"团队运行摘要"});
  await page.goto("/#overview");
  await expect(summary.getByRole("button")).toHaveCount(4);
  await expect(summary.getByRole("button", {name:/^团队员工/})).toContainText(String(agents.length));
  await summary.getByRole("button", {name:/^团队员工/}).press("Enter");
  await expect(page.getByLabel("状态过滤")).toHaveValue("");
  await expect(page.locator(".min-panel .panel-title")).toContainText(agents.length + " 位员工");
  await page.goto("/#overview");
  await summary.getByRole("button", {name:/^工作中员工/}).press("Space");
  await expect(page.getByLabel("状态过滤")).toHaveValue("执行中");
  await page.reload();
  await expect(page.getByLabel("状态过滤")).toHaveValue("执行中");

  for (const [label, state, tab] of [["执行任务", "running", "任务列表"], ["待审批", "approval", "审批"]]) {
    await page.goto("/#overview");
    const response = page.waitForResponse(r => {
      const url = new URL(r.url());
      return url.pathname === "/api/runs" && url.searchParams.get("state") === state && url.searchParams.has("offset");
    });
    await summary.getByRole("button", {name:new RegExp("^" + label)}).press("Enter");
    expect((await response).ok()).toBeTruthy();
    await expect(page.getByLabel("任务状态")).toHaveValue(state);
    await expect(page.getByRole("navigation",{name:"任务与工作流子导航"}).getByRole("button",{name:tab,exact:true})).toHaveAttribute("aria-current","page");
  }
});

test("项目摘要区分当前项目与其他项目的执行员工，零审批仍可进入", async ({page, request}) => {
  const projects = await (await request.get("/api/projects", {headers})).json();
  const project = projects[0];
  const members = await (await request.get("/api/projects/" + project.id + "/members", {headers})).json();
  expect(members.length).toBeGreaterThanOrEqual(2);
  const people = await (await request.get("/api/agents", {headers})).json();
  const worker = people.find((a:{id:string}) => a.id === members[0].agent);
  const elsewhere = members[1].agent;
  const active = {id:"test-project-running", project:project.id, agent:worker.id, status:"running", title:"当前项目执行任务"};
  const failed = {...active, id:"failed", status:"failed", title:"需要处理的失败"};
  const verification = {...active, id:"verification", status:"paused", verification_required:true, title:"需要人工核验"};
  const done = {...active, id:"done", status:"success", title:"历史交付"};
  await page.route("**/api/runs?*", async route => {
    const q = new URL(route.request().url()).searchParams;
    const scoped = q.get("project") === project.id;
    const rows = scoped ? [done, failed, active, verification] : [active, {...active, project:"elsewhere", agent:elsewhere}];
    await route.fulfill({json:rows.filter(r => !q.get("state") || r.status === q.get("state"))});
  });
  const summary = page.getByRole("group",{name:"团队运行摘要"});
  async function selectProject() {
    await page.goto("/#overview");
    await page.getByLabel("工作台项目").selectOption(project.id);
    await expect(summary.getByRole("button",{name:/^工作中员工/}).locator("strong")).toHaveText("1");
  }
  await selectProject();
  const feed = page.locator("section").filter({has:page.getByRole("heading",{name:"任务动态",exact:true})});
  await expect(feed.locator(".item strong")).toHaveText([verification.title,active.title,failed.title,done.title]);
  await summary.getByRole("button",{name:/^团队员工/}).click();
  await expect(page.locator(".min-panel .panel-title")).toContainText(members.length + " 位员工");
  await selectProject();
  await summary.getByRole("button",{name:/^工作中员工/}).press("Enter");
  await expect(page.getByLabel("状态过滤")).toHaveValue("执行中");
  await expect(page.locator(".roster .person strong")).toHaveText([worker.name]);
  await selectProject();
  await summary.getByRole("button",{name:/^执行任务/}).click();
  await expect(page.getByLabel("项目过滤")).toHaveValue(project.id);
  await expect(page.getByLabel("任务状态")).toHaveValue("running");
  await selectProject();
  const approvals = summary.getByRole("button",{name:/^待审批/});
  await expect(approvals.locator("strong")).toHaveText("0");
  await approvals.press("Space");
  await expect(page.getByLabel("项目过滤")).toHaveValue(project.id);
  await expect(page.getByLabel("任务状态")).toHaveValue("approval");
  await expect(page.getByText("没有任务记录。")).toBeVisible();
});
