"use client";
import { useResource } from "./client";

type Operations = {
  working: number; worker_seen: string | null; worker_recent: boolean;
  today_calls: number; today_tokens: number; today_cost: number; unknown_usage: number;
  model_completed: number; model_failed: number; outcomes: Record<string,number>;
  connections: Record<string,number>; load_1m: number | null; api_peak_rss_mb: number | null;
};
export function useOperations() {
  return useResource<Operations>("/operations", 5000);
}
export const stageName: Record<string,string> = {
  chat_routed: "选择处理方式",
  node_acceptance:"节点交付验收",manual_verification:"人工核验记录",node:"节点状态",usage:"模型调用",created:"创建任务",context_window:"组装上下文",recovered:"恢复执行",tool_completed:"工具执行完成",
  tool_failed:"工具调用失败",network_dispatch:"提交外部调用",workflow_node:"工作流节点",planning:"准备执行",
  steered:"补充指令",message:"项目通讯",plan_created:"生成计划",plan_step_started:"开始步骤",
  plan_step_completed:"完成步骤",plan_replanned:"更新计划",plan_replan_requested:"请求重规划",plan_finalized:"完成汇总",
  capability_selection:"选择授权能力",approval_decision:"审批决定",plan_invalid:"计划校验失败",retrying:"重新入队",
};
