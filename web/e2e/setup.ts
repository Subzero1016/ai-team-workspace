import type { FullConfig } from "@playwright/test";

export default async function setup(config: FullConfig) {
  const base=config.projects[0].use.baseURL;
  const health=await fetch(new URL("/api/health",base)).then(r=>r.json());
  if (!["dev","test"].includes(health.environment) || !health.batch || !process.env.TEST_WORKSPACE || process.env.TEST_WORKSPACE==="local")
    throw Error("浏览器验收需要独立的开发或测试批次和样例工作区。");
}
