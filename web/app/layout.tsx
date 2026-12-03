import type { Metadata } from "next";
import "@xyflow/react/dist/style.css";
import "./design-tokens.css";
import "./style.css";
import "./workspace.css";
import "./desktop.css";

export const metadata: Metadata = {
  title: "协作台 · AI 团队工作空间",
  description: "管理 AI 员工、项目、任务和工作流。",
};

export default function Layout({ children }: { children: React.ReactNode }) {
  return <html lang="zh-CN"><body>{children}</body></html>;
}
