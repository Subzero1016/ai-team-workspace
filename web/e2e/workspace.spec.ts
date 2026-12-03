import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  if (process.env.TEST_WORKSPACE) await page.addInitScript(id => sessionStorage.setItem("desk.company",id), process.env.TEST_WORKSPACE);
});

test("管理员从网页创建员工，发送真实模型消息并在刷新后打开历史", async ({ page }) => {
  const name = "网页联调-" + Date.now();
  const errors: string[] = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "工作台", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "AI 团队", exact: true }).first().press("Enter");
  await page.getByRole("button", { name: "新建员工" }).press("Enter");
  await page.getByText("姓名", { exact: true }).locator("..").locator("input").fill(name);
  await page.getByText("职业角色", { exact: true }).locator("..").locator("input").fill("联调助理");
  await page.getByRole("button",{name:"下一步"}).click();
  await page.getByText("模型连接", { exact: true }).locator("..").locator("select").selectOption({ label: "本地 Qwen 2.5" });
  for(let i=0;i<3;i++) await page.getByRole("button",{name:"下一步"}).click();
  await page.getByRole("button", { name: "保存员工" }).press("Enter");
  await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
  await page.getByRole("button",{name:"会话",exact:true}).click();
  await page.getByRole("textbox", { name: "会话名称" }).fill("网页真实会话");
  await page.getByRole("button", { name: "创建会话" }).press("Enter");
  await page.getByRole("textbox", { name: "消息", exact: true }).fill("请回答 3 加 4 等于几，只写数字。");
  await page.getByRole("button", { name: "发送", exact: true }).press("Enter");
  await expect(page.getByText("已完成", { exact: true })).toBeVisible({ timeout: 30_000 });
  await expect(page.locator(".bubble.assistant")).toContainText("7");
  const humanMessage = page.locator(".bubble.human");
  await humanMessage.getByRole("button", { name: "置顶到上下文" }).press("Enter");
  await expect(humanMessage.getByRole("button", { name: "取消置顶" })).toHaveAttribute("aria-pressed", "true");
  await page.locator(".bubble.human").getByRole("button", { name: "分享摘录" }).press("Enter");
  await page.getByLabel("目标项目").selectOption({ label: "本地联调 · 双员工交接" });
  await page.getByLabel("接收成员").selectOption({ label: "联调-编辑员" });
  await page.getByLabel("摘录原文").fill("3 加 4");
  await page.getByRole("button", { name: "授权发送" }).press("Enter");
  await expect(page.getByLabel("摘录原文")).toHaveCount(0);
  await page.reload();
  await page.getByRole("button", { name: "AI 团队", exact: true }).first().press("Enter");
  await page.getByRole("textbox", { name: "搜索员工" }).fill(name);
  await page.getByRole("button", { name: new RegExp(name) }).press("Enter");
  await page.getByRole("button",{name:"会话",exact:true}).click();
  await page.getByRole("button", { name: "网页真实会话", exact: true }).press("Enter");
  await expect(page.locator(".bubble.assistant")).toContainText("7");
  await humanMessage.getByRole("button", { name: "取消置顶" }).press("Enter");
  await expect(humanMessage.getByRole("button", { name: "置顶到上下文" })).toHaveAttribute("aria-pressed", "false");
  await page.getByRole("button",{name:"任务与工作流",exact:true}).click();
  await page.getByRole("button", { name: "工作流", exact: true }).press("Enter");
  await page.getByRole("button", { name: /双员工交接验收/ }).press("Enter");
  await expect(page.locator(".react-flow__node")).toHaveCount(2);
  await page.getByRole("button", { name: "查看执行详情" }).press("Enter");
  await expect(page.getByRole("heading", { name: "双员工交接验收", exact: true }).first()).toBeVisible();
  await page.getByRole("button",{name:"任务与工作流",exact:true}).click();
  await page.getByRole("button", { name: "工作流", exact: true }).press("Enter");
  await page.getByRole("button", { name: "新建流程", exact: true }).press("Enter");
  const workflow = "网页工作流-" + Date.now();
  await page.getByLabel("流程名称").fill(workflow);
  await page.getByRole("button", { name: "任务", exact: true }).press("Enter");
  await page.getByLabel("节点名称").fill("计算");
  await page.getByLabel("分组", {exact:true}).fill("验收分组");
  await page.getByLabel("执行员工").selectOption({ label: name });
  await page.getByLabel("执行说明").fill("只回答数字。2 加 2 等于几？");
  await page.getByText("交付验收条件",{exact:true}).click();
  await page.getByLabel("输出类型").selectOption("number");
  await page.getByLabel("期望值（可选）").fill("4");
  await page.getByRole("button", { name: "应用节点设置" }).press("Enter");
  await page.getByRole("button", { name: "自动排列" }).press("Enter");
  await page.getByLabel("搜索节点").fill("验收分组");
  await page.getByRole("button", {name:"计算",exact:true}).click();
  const node = page.locator(".react-flow__node").first();
  await node.scrollIntoViewIfNeeded();
  await node.evaluate(element => element.scrollIntoView({ block: "center", inline: "center" }));
  const position = await node.boundingBox();
  if (!position) throw new Error("画布节点未显示");
  const before = await node.evaluate(element => (element as HTMLElement).style.transform);
  const x = position.x + position.width / 2;
  const y = position.y + position.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 65, y + 35, { steps: 8 });
  await page.mouse.up();
  await expect.poll(() => node.evaluate(element => (element as HTMLElement).style.transform)).not.toBe(before);
  const moved = await node.evaluate(element => (element as HTMLElement).style.transform);
  const saved = page.waitForResponse(response => response.url().endsWith("/api/workflows") && response.request().method() === "POST");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  expect((await saved).ok()).toBeTruthy();
  await expect(page.getByRole("button", { name: new RegExp(workflow) })).toBeVisible();
  await page.getByRole("button", { name: /双员工交接验收/ }).press("Enter");
  await page.getByRole("button", { name: new RegExp(workflow) }).press("Enter");
  await expect.poll(() => node.evaluate(element => (element as HTMLElement).style.transform)).toBe(moved);
  await expect(page.getByText("已保存",{exact:true})).toBeVisible();
  await node.click();
  await expect(page.getByLabel("分组",{exact:true})).toHaveValue("验收分组");
  await page.getByRole("button", { name: "运行已保存版本" }).press("Enter");
  await expect(page.getByText("已完成", { exact: true }).first()).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", {name:"查看执行详情"}).click();
  await expect(page.getByText(/验收通过 · 修正 0 次/)).toBeVisible();
  expect(errors).toEqual([]);
});

test("手机查看任务检查器，切换主题并从命令面板打开工具中心", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/#tasks");
  await expect(page.getByRole("heading", { name: "任务检查器" })).toBeVisible();
  await page.getByRole("button",{name:"展开检查器"}).click();
  await page.getByRole("button", { name: "上下文", exact: true }).press("Enter");
  await page.getByRole("button", { name: "切换深浅主题" }).press("Enter");
  const theme = await page.locator(".shell").getAttribute("data-theme");
  await page.reload();
  await expect(page.locator(".shell")).toHaveAttribute("data-theme", theme!);
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "搜索工作空间" });
  await dialog.getByRole("textbox").fill("工具中心");
  await dialog.getByRole("button", { name: /工具中心/ }).press("Enter");
  await expect(page.getByRole("heading", { name: "MCP 连接器" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("手机断线重连后可复核并拒绝真实待审批任务", async ({ page, request, context }) => {
  test.skip(!process.env.TEST_WORKSPACE, "审批测试在专用验收公司运行");
  const {createServer}=await import("node:http");
  const server=createServer((req,res)=>{
    let body = "";
    req.setEncoding("utf8").on("data", chunk => { body += chunk; });
    req.on("end", () => {
      const payload = JSON.parse(body);
      const schema = payload.response_format?.json_schema;
      const tool = payload.tools?.[0]?.function.name;
      const message = schema?.name === "native_plan"
        ? {content: JSON.stringify({plan:"统计文字",ready:true,steps:[{step_number:1,description:"统计文字",tool_to_use:null,depends_on:[]}]})}
        : tool ? {content:null,tool_calls:[{id:"count-1",type:"function",function:{name:tool,arguments:JSON.stringify({text:"review"})}}]}
        : {content: JSON.stringify({step_completed_successfully:true,remaining_plan_still_valid:true})};
      res.writeHead(200, {"Content-Type":"application/json"});
      res.end(JSON.stringify({choices:[{message}],usage:{prompt_tokens:8,completion_tokens:12}}));
    });
  });
  await new Promise<void>(done=>server.listen(0,"127.0.0.1",done));
  try{
    const address=server.address(); if(!address||typeof address==="string") throw Error("测试服务未启动");
    const headers={"X-Workspace":process.env.TEST_WORKSPACE!};
    async function create(path:string,data:Record<string,unknown>){const response=await request.post("/api"+path,{headers,data});expect(response.ok()).toBeTruthy();return response.json();}
    const connection=await create("/models",{name:"审批测试模型",model:"review-test",base_url:"http://127.0.0.1:"+address.port+"/v1"});
    const agent=await create("/agents",{name:"审批验收员工",role:"资料员",tools:["terminal.stats"],connection:connection.id});
    const run=await create("/runs",{title:"文字统计审批",agent:agent.id,instruction:"统计文字"});
    await page.setViewportSize({width:390,height:844});await page.goto("/#tasks/"+run.id);
    const approve=page.getByRole("button",{name:"批准",exact:true});
    await expect(approve).toBeVisible({timeout:30000});
    await context.setOffline(true);await page.waitForTimeout(1000);await context.setOffline(false);
    await page.reload();await approve.press("Enter");
    const dialog=page.getByRole("dialog",{name:"审批请求"});await expect(dialog).toContainText("terminal.stats");
    if(process.env.TEST_EVIDENCE_DIR) await page.screenshot({animations:"disabled",path:process.env.TEST_EVIDENCE_DIR+"/手机审批.png"});
    await dialog.getByRole("button",{name:"关闭"}).press("Enter");
    await page.getByRole("button",{name:"拒绝",exact:true}).press("Enter");
    await expect.poll(async()=> (await (await request.get("/api/runs/"+run.id,{headers})).json()).status).toBe("failed");
    const events=await (await request.get("/api/runs/"+run.id+"/events",{headers})).json();
    expect(events.some((e:{kind:string})=>e.kind==="tool_completed")).toBe(false);
  }finally{server.closeAllConnections();await new Promise<void>(done=>server.close(()=>done()));}
});

test("模型回执未知时，桌面与手机刷新后均须等待核实", async ({ page, request }) => {
  const headers = { "X-Workspace": process.env.TEST_WORKSPACE! };
  const { createServer } = await import("node:http");
  let received = 0;
  const model = createServer((req) => {
    received += 1;
    req.socket.destroy();
  });
  await new Promise<void>(resolve => model.listen(0, "127.0.0.1", resolve));
  try {
    const address = model.address();
    if (!address || typeof address === "string") throw Error("模型测试端口不可用");
    async function create(path: string, data: Record<string, unknown>) {
      const reply = await request.post("/api" + path, { headers, data });
      expect(reply.ok()).toBeTruthy();
      return reply.json();
    }
    const connection = await create("/models", { name: "回执测试", model: "fixture", base_url: `http://127.0.0.1:${address.port}/v1` });
    const agent = await create("/agents", { name: "核对员", role: "核对员", connection: connection.id, memory: false });
    const run = await create("/runs", { title: "核对归档编号", instruction: "核对归档单", agent: agent.id });
    await expect.poll(async () => (await (await request.get("/api/runs/" + run.id, {headers})).json()).verification_required).toBe(true);
    await page.addInitScript(id => sessionStorage.setItem("desk.company", id), process.env.TEST_WORKSPACE!);
    for (const width of [1440, 390]) {
      await page.setViewportSize({width, height: width === 390 ? 844 : 900});
      await page.goto("/#tasks/" + run.id);
      await page.reload();
      await expect(page.getByRole("status").filter({hasText: "等待人工核验"})).toBeVisible();
      await expect(page.getByRole("button", {name: "继续", exact: true})).toBeDisabled();
      await expect(page.getByRole("button", {name: "取消", exact: true})).toBeEnabled();
      await expect(page.getByRole("region", {name: "任务计划"})).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      if (process.env.PLANNING_EVIDENCE_DIR) await page.screenshot({path: process.env.PLANNING_EVIDENCE_DIR + "/待核实-" + width + ".png"});
    }
    expect(received).toBe(1);
  } finally {
    model.closeAllConnections();
    await new Promise<void>(resolve => model.close(() => resolve()));
  }
});
