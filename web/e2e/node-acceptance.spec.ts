import { expect, test } from "@playwright/test";

test("节点业务验收耗尽后，手机可查失败原因和下游阻塞", async ({ page, request }) => {
  const workspace = process.env.TEST_WORKSPACE;
  test.skip(!workspace, "使用独立验收工作区");
  test.setTimeout(90_000);
  const headers = { "X-Workspace": workspace! };
  async function create(path: string, data: unknown) {
    const reply = await request.post("/api" + path, { headers, data });
    expect(reply.ok()).toBeTruthy();
    return reply.json();
  }
  const model = await create("/models", {name:"节点验收模型",model:"Qwen2.5-0.5B-Instruct",base_url:"http://127.0.0.1:8088/v1"});
  const agent = await create("/agents", {name:"节点验收员",role:"核对员",connection:model.id,memory:false});
  const flow = await create("/workflows", {name:"交付复核",nodes:[
    {id:"sum",kind:"task",label:"计算总数",agent:agent.id,text:"只回答数字：3 加 4 等于几？",contract:{kind:"number",equals:"99999",corrections:1}},
    {id:"archive",kind:"task",label:"归档结果",agent:agent.id,text:"确认收件"}
  ],edges:[{id:"dependency",source:"sum",target:"archive"}]});
  const run = await create("/workflows/"+flow.id+"/run", {});
  await page.addInitScript(id=>sessionStorage.setItem("desk.company",id),workspace!);
  await page.setViewportSize({width:390,height:844});
  await page.goto("/#tasks/"+run.id);
  const failed = page.getByText("验收失败 · 修正 1 次",{exact:true});
  await expect(failed).toBeVisible({timeout:60_000});
  await expect(page.getByText("节点验收失败：数值与期望值不一致",{exact:true}).first()).toBeVisible();
  await expect(page.getByText("上游未放行 · 计算总数",{exact:true})).toBeVisible();
  const state = await (await request.get("/api/runs/"+run.id,{headers})).json();
  expect(state.nodes.archive.run).toBeUndefined();
  expect(state.status).toBe("failed");
  await failed.scrollIntoViewIfNeeded();
  if(process.env.TEST_EVIDENCE_DIR) await page.screenshot({path:process.env.TEST_EVIDENCE_DIR+"/手机节点验收.png"});
});
