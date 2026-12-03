import { expect, test } from "@playwright/test";

test("创建统一引擎任务，在刷新后核对步骤和模型用量", async ({ page, request }) => {
  const workspace = process.env.TEST_WORKSPACE;
  test.skip(!workspace, "使用独立验收工作区");
  test.setTimeout(120_000);
  const headers = { "X-Workspace": workspace! };
  const model = await request.post("/api/models", {headers, data: {
    name: "规划验收 " + Date.now(), model: "Qwen2.5-0.5B-Instruct", base_url: "http://127.0.0.1:8088/v1",
  }});
  expect(model.ok()).toBeTruthy();
  const agent = await request.post("/api/agents", {headers, data: {
    name: "规划验收员", role: "资料员", connection: (await model.json()).id, memory: false,
  }});
  expect(agent.ok()).toBeTruthy();
  await page.addInitScript(id => sessionStorage.setItem("desk.company", id), workspace!);
  await page.goto("/#tasks/new");
  await expect(page.getByLabel("执行模式")).toHaveCount(0);
  await page.getByLabel("执行员工").selectOption((await agent.json()).id);
  await page.getByLabel("任务标题").fill("提取并核对归档编号");
  await page.getByLabel("任务说明").fill("归档单写明编号 H42。请核对，只回答编号。");
  const evidence = process.env.PLANNING_EVIDENCE_DIR;
  if (evidence) await page.locator("form.form-grid").screenshot({path: evidence + "/创建任务-修改后.png"});
  await page.getByRole("button", {name: "加入执行队列"}).click();
  const panel = page.getByRole("region", {name: "任务计划"});
  await expect(panel).toContainText("已汇总", {timeout: 80_000});
  await page.reload();
  expect(await panel.getByRole("listitem").count()).toBeGreaterThanOrEqual(1);
  await panel.getByText("规划详情", {exact:true}).click();
  await expect(panel).toContainText("版本 1");
  await expect(panel).toContainText(/实际用量 · 输入 \d+ \/ 输出 \d+ Token/);
  if (evidence) await panel.screenshot({path: evidence + "/任务计划.png"});
  await expect(panel).toContainText("初始规划 · 版本待定");
  await expect(panel).not.toContainText(/NaN|Infinity|undefined|Invalid Date/);
  await page.getByRole("button",{name:"展开检查器"}).click();
  await page.getByRole("button",{name:"用量",exact:true}).click();
  const summary = page.getByLabel("分阶段用量");
  await expect(summary).toContainText("已知实际用量");
  await expect(summary).toContainText("汇总");
  for(const theme of ["light","dark"] as const){
    await page.setViewportSize({width:1440,height:900});
    await page.emulateMedia({colorScheme:theme});
    for(const width of [1280,1440,1920]){
      await page.setViewportSize({width,height:width===1280?800:width===1920?1080:900});
      await expect(page.locator(".shell")).toHaveAttribute("data-theme", theme);
      await summary.scrollIntoViewIfNeeded();
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
      if(evidence) await page.screenshot({path:evidence+`/阶段用量-${theme}-${width}.png`});
    }
  }
  // Replay the same persisted event batch using historical protocol shapes.
  await page.route(/\/api\/runs\/[^/]+\/events(?:\?|$)/, async route=>{
    const original=await route.fetch();
    const rows=await original.json();
    const usage=rows.find((r:{kind:string;phase?:string})=>r.kind==="usage"&&r.phase==="planning");
    expect(usage).toBeTruthy();
    delete usage.version;delete usage.version_state;
    rows.push({...usage,id:Math.max(...rows.map((r:{id:number})=>Number(r.id)))+1,phase:"replanning",version:2});
    await route.fulfill({response:original,json:rows});
  });
  await page.reload();
  await panel.getByText(/规划调用明细/).click();
  await expect(panel).toContainText("初始规划 · 版本未记录");
  await expect(panel).toContainText("重规划 · 版本 2");
  await expect(panel).not.toContainText(/NaN|undefined|Infinity/);
});
