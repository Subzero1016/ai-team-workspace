import { expect, test } from "vitest";
import { limits } from "./client";

test("未填写的限额与后端的新建任务默认设置一致", () => {
  expect(limits(new FormData())).toEqual({
    total_calls: 0, total_cost: 0, concurrency: 4, max_calls: 16, max_tokens: 20000, max_cost: 10, timeout: 600,
  });
});

test("保存用户输入的累计配额", () => {
  const form = new FormData();
  form.set("total_cost", "0.25");
  form.set("total_calls", "3");
  expect(limits(form)).toMatchObject({ total_cost: 0.25, total_calls: 3 });
});

test("审批状态提供可读文本，颜色以外也可辨识", async () => {
  const { createElement } = await import("react");
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { Status } = await import("./client");
  expect(renderToStaticMarkup(createElement(Status, { status: "approval" }))).toContain("等待审批");
  expect(renderToStaticMarkup(createElement(Status, { status: "failed" }))).toContain("失败");
});

test("初始规划、重规划和历史事件使用真实版本", async()=>{
  const {planVersion,metric,date}=await import("./client");
  expect(planVersion(null,"pending")).toBe("版本待定");
  expect(planVersion(2)).toBe("版本 2");
  for(const invalid of [null,undefined,NaN,Infinity,-1,0,"1"]){expect(planVersion(invalid)).toBe("版本未记录");}
  for(const invalid of [null,undefined,NaN,Infinity])expect(metric(invalid)).toBe("未知");
  expect(date("invalid")).toBe("时间未知");
});
