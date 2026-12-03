"use client";
import type { Go, PageName } from "./page-types";
import { Projects } from "./projects";
import { Tasks } from "./tasks";
import { Workflows } from "./workflows";
import { KnowledgeDesk, Monitor } from "./workspace-views";
import { Audit } from "./employees";
import { Overview } from "./overview";
import { useRows } from "./client";
export { SkillLibrary as SkillsArea } from "./agent-capabilities";
function Dashboard({ go }: { go: Go }) {
  const agents = useRows("/agents"),
    projects = useRows("/projects"),
    runs = useRows("/runs?all_projects=true", true, 4000);
  return (
    <Overview
      go={go}
      agents={agents.rows}
      projects={projects.rows}
      runs={runs.rows}
      loading={runs.loading}
      error={runs.error || agents.error || projects.error}
    />
  );
}
export function StageArea({
  page,
  initial,
  go,
}: {
  page: PageName;
  initial: string;
  go: Go;
}) {
  switch (page) {
    case "overview":
      return <Dashboard go={go} />;
    case "projects":
      return <Projects initial={initial} />;
    case "tasks":
      return <Tasks initial={initial} />;
    case "workflows":
      return <Workflows onRun={(id) => go("tasks", id)} />;
    case "knowledge":
      return <KnowledgeDesk />;
    case "health":
      return (
        <>
          <Monitor />
          <Audit />
        </>
      );
    default:
      return null;
  }
}
