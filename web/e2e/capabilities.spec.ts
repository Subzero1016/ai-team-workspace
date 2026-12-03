import { expect, test } from "@playwright/test";
test("员工独立绑定 Skill、预览命中、授权并实际测试 MCP", async ({
  page,
  request,
}) => {
  test.skip(!process.env.TEST_WORKSPACE, "使用独立验收工作区");
  const id = process.env.TEST_WORKSPACE!;
  const created = await request.post("/api/agents", {
    headers: { "X-Workspace": id },
    data: { name: "能力验收-" + Date.now(), role: "审核员" },
  });
  expect(created.ok()).toBeTruthy();
  const agent = await created.json();
  await page.addInitScript(
    (id) => sessionStorage.setItem("desk.company", id),
    id,
  );
  await page.goto("/#employees/" + agent.id);
  await page.getByRole("button",{name:"员工设置"}).click();
  await page.getByRole("button", { name: "能力", exact: true }).click();
  await page.getByRole("button", { name: "新建 Skill" }).click();
  const name = "交付核验-" + Date.now();
  await page.getByLabel("Skill 名称").fill(name);
  await page.getByLabel("用途摘要").fill("交付前检查");
  await page.getByLabel("方法正文").fill("检查交付物是否齐全，列出缺项。");
  await page.getByLabel("触发词").fill("检查交付");
  await page.getByRole("button", { name: "创建 Skill", exact: true }).click();
  const card = page
    .locator("article")
    .filter({ has: page.getByRole("heading", { name, exact: true }) });
  await card.getByRole("button", { name: "绑定到员工" }).click();
  await page.getByLabel("搜索 Skill").fill(name);
  await page.getByLabel("预览任务").fill("请检查交付");
  await page.getByRole("button", { name: "预览匹配" }).click();
  await expect(page.getByText("命中 1 项 Skill · 提供 0 个工具")).toBeVisible();
  if (process.env.TEST_EVIDENCE_DIR)
    await page.screenshot({
      path: process.env.TEST_EVIDENCE_DIR + "/Skills.png",
    });
  await page.keyboard.press("Escape");
  await page.goto("/#tools");
  await page.getByRole("button",{name:"连接只读示例"}).click();
  await expect(page.getByText("声明只读",{exact:true})).toBeVisible();
  await page.goto("/#chat/"+agent.id);
  await page.getByRole("button",{name:"员工设置"}).click();
  await page.getByRole("button",{name:"能力",exact:true}).click();
  await expect(page.getByText("声明只读",{exact:true})).toBeVisible();
  await page.getByRole("button",{name:"授权此工具"}).click();
  await page.getByText("高级能力 · 回执与安全重放",{exact:true}).click();
  await expect(page.getByText(/回执查询 · 未声明/)).toBeVisible();
  await page.getByRole("button", { name: "保存授权" }).click();
  await page.getByLabel("示例参数").fill("协作台");
  await page.getByRole("button", { name: "测试调用" }).click();
  await expect(
    page.getByRole("status").filter({ hasText: "字符数 3" }),
  ).toBeVisible();
  if (process.env.TEST_EVIDENCE_DIR)
    await page.locator("section.cap-section").filter({has:page.getByRole("heading",{name:"MCP 连接器"})}).screenshot({ path: process.env.TEST_EVIDENCE_DIR + "/MCP.png" });
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.getByRole("status").filter({hasText:"字符数 3"}).scrollIntoViewIfNeeded();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  if (process.env.TEST_EVIDENCE_DIR)
    await page.screenshot({
      path: process.env.TEST_EVIDENCE_DIR + "/桌面工具授权.png",
    });
  await page.getByRole("button", { name: "撤销授权" }).click();
  await expect(page.getByRole("button", { name: "测试调用" })).toHaveCount(0);
});

test("远程 HTTP 登记策略与同范围授权",async({page,request})=>{
  const {createServer}=await import("node:http");
  const methods:string[]=[];
  const server=createServer(async(req,res)=>{
    if(req.method!=="POST"){res.writeHead(405).end();return;}
    const chunks=[];
    for await(const part of req)chunks.push(part);
    const message=JSON.parse(Buffer.concat(chunks).toString());
    methods.push(message.method);
    if(message.id==null){res.writeHead(202).end();return;}
    const result=message.method==="initialize"
      ? {protocolVersion:message.params.protocolVersion,capabilities:{tools:{}},serverInfo:{name:"ui-test",version:"1"}}
      : {tools:[{name:"lookup",description:"读取测试条目",annotations:{readOnlyHint:true},inputSchema:{type:"object",properties:{code:{type:"string",description:"条目号",examples:["A1"]}},required:["code"]}}]};
    res.writeHead(200,{"Content-Type":"application/json"}).end(JSON.stringify({jsonrpc:"2.0",id:message.id,result}));
  });
  await new Promise<void>(done=>server.listen(Number(process.env.TEST_MCP_PORT || 0),"127.0.0.1",done));
  try{
    const addr=server.address();if(!addr||typeof addr==="string")throw Error("测试 MCP 地址不可用");
    const workspace=process.env.TEST_WORKSPACE!;
    await page.addInitScript(id=>sessionStorage.setItem("desk.company",id),workspace);
    const headers={"X-Workspace":workspace};
    const agent=await (await request.post("/api/agents",{headers,data:{name:"授权范围回归",role:"核对员"}})).json();
    await page.goto("/#tools");
    await page.getByText("添加远程 HTTP 连接",{exact:true}).click();
    const name="HTTP 连接 "+Date.now();
    await page.getByLabel("服务名称").fill(name);
    await page.getByLabel("Streamable HTTP 地址").fill("http://127.0.0.1:"+addr.port+"/mcp");
    await page.getByRole("button",{name:"测试并保存连接"}).click();
    if(!process.env.TEST_MCP_PORT){
      await expect(page.getByRole("alert").filter({hasText:"需要管理员显式登记地址"})).toBeVisible();
      expect(methods).toHaveLength(0);
      return;
    }
    await expect(page.getByRole("heading",{name:name+" 的工具"})).toBeVisible();
    expect(methods).toEqual(expect.arrayContaining(["initialize","tools/list"]));
    await expect(page.getByText("条目号 · 示例", {exact:false})).toBeVisible();
    await page.getByRole("button",{name:"授权此工具"}).click();
    await page.getByLabel("授权员工",{exact:true}).selectOption(agent.id);
    await page.getByLabel("调用额度").fill("3");
    await page.getByRole("button",{name:"保存授权"}).click();
    await page.getByRole("button",{name:"修改授权"}).click();
    await page.getByLabel("调用额度").fill("7");
    const saved=page.waitForResponse(r=>r.url().endsWith("/grants") && r.request().method()==="POST");
    await page.locator("form").filter({has:page.getByLabel("调用额度")}).getByRole("button",{name:/保存/}).click();
    expect((await (await saved).json()).max_calls).toBe(7);
    const read=async()=>(await (await request.get("/api/mcp-grants?agent="+agent.id,{headers})).json()).filter((g:{active:boolean})=>g.active);
    expect(await read()).toHaveLength(1);
    await page.getByRole("button",{name:"撤销授权"}).click();
    await expect.poll(read).toHaveLength(0);
  }finally{server.closeAllConnections();await new Promise<void>(done=>server.close(()=>done()));}
});
