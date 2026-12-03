import {expect,test} from "@playwright/test";
import {createServer} from "node:http";
import {mkdir} from "node:fs/promises";
import {join} from "node:path";

const workspace=process.env.TEST_WORKSPACE!;
const headers={"X-Workspace":workspace};
test.beforeEach(async({page})=>{
  await page.addInitScript(id=>sessionStorage.setItem("desk.company",id),workspace);
});

test("五个工作区域、旧链接和手机键盘导航",async({page})=>{
  await page.goto("/");
  const nav=page.getByRole("navigation",{name:"主导航"});
  await expect(nav.getByRole("button")).toHaveText(["工作台","AI 团队","任务与工作流","知识与能力","系统设置"]);
  for(const [hash,label] of Object.entries({overview:"工作台",employees:"AI 团队",projects:"AI 团队",tasks:"任务与工作流",workflows:"任务与工作流",skills:"知识与能力",tools:"知识与能力",knowledge:"知识与能力",health:"系统设置",models:"系统设置"})){
    await page.goto("/#"+hash);
    await expect(nav.getByRole("button",{name:label,exact:true})).toHaveAttribute("aria-current","page");
    await expect(page.locator("main h1")).toBeVisible();
  }
  await page.setViewportSize({width:390,height:844});
  await expect(nav).toBeHidden();
  await page.getByRole("button",{name:/工作区域/}).press("Enter");
  await nav.getByRole("button",{name:"知识与能力"}).press("Enter");
  await page.getByRole("navigation",{name:"知识与能力子导航"}).getByRole("button",{name:"Skills 库"}).press("Enter");
  await expect(page.getByRole("heading",{name:"Skills 库",exact:true})).toBeVisible();
});

test("高级任务保留折叠字段并经正式入口提交",async({page,request})=>{
  const agents=await (await request.get("/api/agents",{headers})).json();
  const parentRuns=await (await request.get("/api/runs?all_projects=true",{headers})).json();
  const dependency=parentRuns.find((r:{status:string;workflow?:boolean;project:string;agent:string})=>r.status==="success"&&!r.workflow&&r.project&&r.agent);
  expect(dependency).toBeTruthy();
  await page.goto("/#tasks/new?project="+dependency.project+"&agent="+dependency.agent);
  await expect(page.getByLabel("任务标题")).toBeVisible();
  await expect(page.getByLabel("父任务",{exact:true})).toBeHidden();
  const more=page.getByText("更多选项",{exact:true});
  await more.click();
  await page.getByRole("group",{name:"任务依赖"}).locator('input[value="'+dependency.id+'"]').check();
  await more.click();await more.click();
  await expect(page.getByRole("group",{name:"任务依赖"}).locator('input[value="'+dependency.id+'"]')).toBeChecked();
  await page.getByLabel("任务标题").fill("界面控制回归 "+Date.now());
  await page.getByLabel("任务说明").fill("只回答数字：3 加 4 等于几？");
  const created=page.waitForResponse(r=>r.url().endsWith("/api/runs")&&r.request().method()==="POST");
  await page.getByRole("button",{name:"加入执行队列"}).click();
  const run=await (await created).json();
  expect(run.depends).toContain(dependency.id);
  expect(agents.some((a:{id:string})=>a.id===run.agent)).toBeTruthy();
  await expect(page.getByRole("status").filter({hasText:"已进入执行队列"})).toBeVisible();
});

for(const [width,height] of [[1440,900],[1280,800],[1920,1080]]){
  for(const theme of ["light","dark"]){
    test(`主要页面视觉与溢出 ${width} ${theme}`,async({page,request},info)=>{
      const agents=await (await request.get("/api/agents",{headers})).json();
      const projects=await (await request.get("/api/projects",{headers})).json();
      const runs=await (await request.get("/api/runs?all_projects=true&state=success",{headers})).json();
      const issues:string[]=[];
      page.on("pageerror",e=>issues.push(e.message));
      await page.setViewportSize({width,height});
      await page.addInitScript(value=>localStorage.setItem("desk.theme",value),theme);
      const folder=process.env.UI_VISUAL_DIR||info.outputPath("screenshots");
      await mkdir(folder,{recursive:true});
      for(const [name,hash] of Object.entries({工作台:"overview",员工列表:"employees/?",员工详情:"employees/"+agents[0].id,项目团队:"projects/"+projects[0].id,任务工作台:"tasks/"+runs[0].id,创建任务:"tasks/new",知识:"knowledge",MCP:"tools",Skills:"skills",工作流:"workflows",系统设置:"models",运行状态:"health"})){
        await page.goto("/#"+hash);
        await expect(page.locator(".shell")).toHaveAttribute("data-theme",theme);
        const titles:Record<string,string>={工作台:"工作台",员工列表:"员工目录",员工详情:agents[0].name,项目团队:"项目与团队",任务工作台:"任务工作台",创建任务:"任务工作台",知识:"记忆与知识",MCP:"工具中心",Skills:"Skills 库",工作流:"工作流",系统设置:"设置与模型",运行状态:"系统状态"};
        await expect(page.getByRole("main").getByRole("heading",{name:titles[name],exact:true}).first()).toBeVisible();
        if(name==="工作台"){
          await expect(page.locator(".metrics-strip strong").first()).toHaveText(/^\d+$/);
          await expect(page.locator(".overview-grid .item").first()).toBeVisible();
        }
        if(name==="员工列表")await expect(page.locator(".directory .item a").first()).toBeVisible();
        if(name==="MCP")await expect(page.locator(".tool-card").first()).toBeVisible();
        if(name==="Skills")await expect(page.locator("article.cap-item").first()).toBeVisible();
        if(name==="知识")await expect(page.getByLabel("知识所属项目").locator("option").nth(1)).toBeAttached();
        if(name==="系统设置")await expect(page.locator(".list-pane .item").first()).toBeVisible();
        if(name==="创建任务")await expect(page.getByLabel("执行员工").locator("option").nth(1)).toBeAttached();
        if(name==="员工详情")await expect(page.getByRole("heading",{name:agents[0].name,exact:true})).toBeVisible();
        if(name==="项目团队")await expect(page.getByRole("heading",{name:"团队负责人"})).toBeVisible();
        if(name==="任务工作台")await expect(page.getByRole("heading",{name:"任务检查器"})).toBeVisible();
        if(name==="运行状态"){
          const health = await (await request.get("/api/health")).json();
          await expect(page.getByText("API 构建", {exact:true}).locator("..").locator("dd")).toHaveText(health.api_build);
          await expect(page.getByText("Worker 构建", {exact:true}).locator("..").locator("dd")).toHaveText(health.worker_build);
        }
        if(name==="工作流")await page.getByRole("button",{name:/双员工交接验收/}).first().click();
        await page.evaluate(()=>document.fonts.ready);
        await expect(page.locator("main")).not.toContainText(/\bNaN\b|\bundefined\b|Invalid Date/);
        expect(await page.evaluate(()=>document.documentElement.scrollWidth),name).toBeLessThanOrEqual(width);
        if(name==="工作流")await page.locator(".canvas").scrollIntoViewIfNeeded();
        if(name==="MCP")await page.getByRole("heading",{name:"MCP 连接器"}).scrollIntoViewIfNeeded();
        await page.screenshot({path:join(folder,`${name}-${width}-${theme}.png`),animations:"disabled"});
      }
      expect(issues).toEqual([]);
    });
  }
}

test("通过详情暂停、恢复和取消等待依赖的任务",async({page,request})=>{
  const api=async(path:string,data:object={})=>{
    const res=await request.post("/api"+path,{headers,data});
    expect(res.ok(),await res.text()).toBeTruthy();return res.json();
  };
  const agents=await (await request.get("/api/agents",{headers})).json();
  const agent=agents.find((a:{name:string})=>a.name==="联调-调研员");
  const blocker=await api("/runs",{title:"控制回归前置任务",instruction:"完成简短核对",agent:agent.id});
  await api("/runs/"+blocker.id+"/control/pause");
  try{
    const target=await api("/runs",{title:"依赖中的任务",instruction:"完成简短核对",agent:agent.id,depends:[blocker.id]});
    await page.goto("/#tasks/"+target.id);
    for(const [label,action,state] of [["暂停","pause","paused"],["继续","resume","queued"],["取消","cancel","cancelled"]]){
      const ack=page.waitForResponse(r=>r.url().endsWith("/control/"+action)&&r.request().method()==="POST");
      await page.getByRole("button",{name:label,exact:true}).click();
      expect((await (await ack).json()).status).toBe(state);
      expect((await (await request.get("/api/runs/"+target.id,{headers})).json()).status).toBe(state);
    }
    await expect(page.locator(".run-main .panel-title .status")).toHaveText("已取消");
  }finally{await api("/runs/"+blocker.id+"/control/cancel");}
});

// Fix the provider's business output so both branch paths are reproducible.
// The browser, API, worker, native planner, condition evaluation and persistence are real.
const flowTest=test.extend<{fixtureAgent:string}>({
  fixtureAgent:async({request},use)=>{
    const server=createServer(async(req,res)=>{
      const body=[];
      for await(const chunk of req)body.push(chunk);
      const schema=JSON.parse(Buffer.concat(body).toString()).response_format?.json_schema?.name;
      const answers:Record<string,unknown>={
        native_plan:{plan:"核对并交付",ready:true,steps:[{step_number:1,description:"核对并交付",tool_to_use:null,depends_on:[]}]},
        next_step:"核对并交付", step_ok:true,
        StepObservation:{step_completed_successfully:true,remaining_plan_still_valid:true},
      };
      const content=answers[schema] ?? {approved:true,score:8};
      res.writeHead(200,{"Content-Type":"application/json"});
      res.end(JSON.stringify({choices:[{message:{content:JSON.stringify(content)}}],usage:{prompt_tokens:8,completion_tokens:12}}));
    });
    await new Promise<void>(done=>server.listen(0,"127.0.0.1",done));
    try{
      const address=server.address();
      if(!address || typeof address==="string")throw Error("测试模型地址不可用");
      const model=await request.post("/api/models",{headers,data:{name:"条件测试模型",model:"flow-fixture",base_url:"http://127.0.0.1:"+address.port+"/v1"}});
      expect(model.ok()).toBeTruthy();
      const agent=await request.post("/api/agents",{headers,data:{name:"条件测试员",role:"核验员",connection:(await model.json()).id,memory:false}});
      expect(agent.ok()).toBeTruthy();
      await use((await agent.json()).id);
    }finally{
      server.closeAllConnections();
      await new Promise<void>(done=>server.close(()=>done()));
    }
  }
});

for(const composite of [false,true]){
  flowTest(`条件模板保存、重开并执行${composite?"组合":"简单"}分支`,async({page,request,fixtureAgent})=>{
    test.setTimeout(90000);
    await page.goto("/#workflows");
    await page.getByRole("button",{name:"执行→条件→分支",exact:true}).click();
    const name=(composite?"组合条件":"简单条件")+Date.now();
    await page.getByLabel("流程名称").fill(name);
    await page.getByLabel("执行员工").selectOption(fixtureAgent);
    await page.getByLabel("执行说明").fill('只返回 JSON 对象 {"approved":true,"score":8}');
    await page.getByText("交付验收条件",{exact:true}).click();
    await page.getByLabel("输出类型").selectOption("json");
    await page.getByLabel("期望值（可选）").fill('{"approved":true,"score":8}');
    await page.getByRole("button",{name:"应用节点设置"}).click();
    for(const label of ["通过","修订"]){
      await page.getByLabel("选择节点").selectOption({label});
      await page.getByLabel("执行员工").selectOption(fixtureAgent);
      await page.getByRole("button",{name:"应用节点设置"}).click();
    }
    await page.getByLabel("选择节点").selectOption({label:"检查结果"});
    if(composite){
      await page.getByLabel("比较方式").selectOption("and");
      await page.getByRole("button",{name:"添加条件"}).click();
      await page.getByLabel("比较方式").nth(2).selectOption("gte");
      await page.getByLabel("字段路径").nth(1).fill("score");
      await page.getByLabel("比较值").fill("9");
      await page.getByRole("button",{name:"应用节点设置"}).click();
    }
    const saved=page.waitForResponse(r=>r.url().endsWith("/api/workflows")&&r.request().method()==="POST");
    await page.getByRole("button",{name:"保存",exact:true}).click();
    const flow=await (await saved).json();
    await page.reload();
    await page.getByRole("button",{name:new RegExp(name)}).click();
    await page.locator(".react-flow__node").filter({hasText:"检查结果"}).click();
    await expect(page.getByLabel("比较方式").first()).toHaveValue(composite?"and":"eq");
    const submitted=page.waitForResponse(r=>r.request().method()==="POST"&&r.url().includes("/workflows/"+flow.id+"/run"));
    await page.getByRole("button",{name:"运行已保存版本"}).click();
    const run=await (await submitted).json();
    const read=async()=>(await request.get("/api/runs/"+run.id,{headers})).json();
    await expect.poll(async()=>(await read()).status,{timeout:60000}).toBe("success");
    const final=await read();
    const gate=flow.graph.nodes.find((n:{kind:string})=>n.kind==="condition");
    expect(final.version).toBe(flow.version);
    expect(final.nodes[gate.id].branch).toBe(composite?"no":"yes");
    expect(Object.values(final.nodes).filter(n=>(n as {status:string}).status==="skipped")).toHaveLength(1);
  });
}

test("Skills 库显示无权限原因和恢复提示",async({page})=>{
  await page.route("**/api/skills?*",route=>route.fulfill({status:403,json:{detail:"没有读取该项目方法库的权限"}}));
  await page.goto("/#skills");
  await expect(page.getByRole("alert").filter({hasText:"没有读取该项目方法库的权限"})).toContainText("请检查当前工作空间及方法库范围");
  await expect(page.getByText("从系统示例开始",{exact:false})).toHaveCount(0);
});

test("手机放大文字后可用键盘访问主要操作并关闭对话框",async({page})=>{
  await page.setViewportSize({width:390,height:844});
  await page.goto("/#overview");
  await page.addStyleTag({content:"body, button, select, input, summary {font-size:20px !important;}"});
  const switcher=page.getByRole("button",{name:"切换公司工作空间"});
  await switcher.press("Enter");
  await expect(page.getByRole("dialog",{name:"公司工作空间"})).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(switcher).toBeFocused();
  await page.getByRole("button",{name:"分派任务"}).press("Enter");
  await expect(page.getByLabel("任务标题")).toBeVisible();
  const submit=page.getByRole("button",{name:"加入执行队列"});
  await submit.scrollIntoViewIfNeeded();
  expect(await submit.evaluate(b=>b.scrollWidth<=b.clientWidth+1)).toBeTruthy();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test("键盘移除和恢复工作流连线",async({page})=>{
  await page.goto("/#workflows");
  await page.getByRole("button",{name:"调研→汇总",exact:true}).press("Enter");
  await page.getByText("管理节点连线",{exact:true}).press("Enter");
  const remove=page.getByRole("button",{name:"移除通往汇总的连线"});
  await remove.press("Enter");
  await expect(remove).toHaveCount(0);
  await page.getByLabel("连接到节点").selectOption({label:"汇总"});
  await page.getByRole("button",{name:"添加连线"}).press("Enter");
  await expect(remove).toBeVisible();
});

test("通过方法库升级并读取原始版本",async({page})=>{
  await page.goto("/#skills");
  const name="版本回归"+Date.now();
  await page.getByRole("button",{name:"新建 Skill"}).click();
  await page.getByLabel("Skill 名称").fill(name);
  await page.getByLabel("用途摘要").fill("检查版本切换");
  await page.getByLabel("方法正文").fill("第一版内容");
  await page.getByRole("button",{name:"创建 Skill",exact:true}).click();
  const item=page.locator("article").filter({has:page.getByRole("heading",{name,exact:true})});
  await item.getByText("管理 Skill",{exact:true}).click();
  await item.getByRole("button",{name:"编辑新版本"}).click();
  await page.getByLabel("方法正文").fill("第二版内容");
  await page.getByRole("button",{name:"保存新版本"}).click();
  await expect(item).toContainText("v2");
  await item.getByText("历史版本",{exact:true}).click();
  await expect(item.locator("pre")).toHaveText("第二版内容");
  await item.getByLabel("查看版本").selectOption("1");
  await expect(item.locator("pre")).toHaveText("第一版内容");
});
