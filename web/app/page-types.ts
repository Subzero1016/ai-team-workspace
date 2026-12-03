export type PageName =
  | "chat"
  | "overview"
  | "employees"
  | "projects"
  | "tasks"
  | "workflows"
  | "knowledge"
  | "models"
  | "tools"
  | "skills"
  | "spaces"
  | "appearance"
  | "health";
export type Go = (page: PageName, key?: string) => void;
