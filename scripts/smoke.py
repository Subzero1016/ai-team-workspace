"""Real HTTP smoke check through the isolated web reverse proxy and separate worker."""

import argparse
import json
import time

import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:3000")
    parser.add_argument("--model", default="Qwen2.5-0.5B-Instruct")
    parser.add_argument("--model-url", default="http://127.0.0.1:8088/v1")
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args()
    with httpx.Client(
        base_url=args.url + "/api", timeout=15, headers={"X-Workspace": args.workspace}
    ) as client:
        health = client.get("/health").raise_for_status().json()
        if (
            health.get("environment") not in {"dev", "test"}
            or not health.get("batch")
            or args.workspace == "local"
        ):
            raise SystemExit("冒烟测试需要隔离批次和明确的样例工作区")
        assert health["database"] == "postgresql"

        def send(path, **value):
            response = client.post(path, json=value)
            response.raise_for_status()
            return response.json()

        def wait(key):
            for _ in range(120):
                result = client.get(f"/runs/{key}").json()
                if result["status"] in {"success", "failed", "cancelled", "approval"}:
                    assert result["status"] == "success", result
                    return result
                time.sleep(0.5)
            raise RuntimeError("运行超时")

        name = "本地 Qwen 2.5"
        connection = next((row for row in client.get("/models").json() if row["name"] == name), None)
        if not connection:
            connection = send("/models", name=name, model=args.model, base_url=args.model_url)
        model_result = send(f"/models/{connection['id']}/test")
        workflow = next(
            (row for row in client.get("/workflows").json() if row["name"] == "双员工交接验收"), None
        )
        if workflow:
            project = workflow["project"]
            source, recipient = [node["agent"] for node in workflow["graph"]["nodes"]]
        else:
            source, recipient = [
                send(
                    "/agents",
                    name=f"联调-{name}",
                    role=role,
                    connection=connection["id"],
                    prompt="按用户要求简短回复。",
                )["id"]
                for name, role in [("调研员", "调研分析"), ("编辑员", "编辑")]
            ]
            project = send("/projects", name="本地联调 · 双员工交接", leader=source)["id"]
            client.put(f"/projects/{project}/members/{recipient}", json={}).raise_for_status()
            workflow = send(
                "/workflows",
                name="双员工交接验收",
                project=project,
                nodes=[
                    {
                        "id": "first",
                        "kind": "task",
                        "label": "写作",
                        "agent": source,
                        "text": "写出火星的名字，只写两个汉字。",
                        "x": 20,
                        "y": 80,
                    },
                    {
                        "id": "second",
                        "kind": "task",
                        "label": "交付",
                        "agent": recipient,
                        "text": "复述交接中的行星名字，只写两个汉字。",
                        "x": 280,
                        "y": 80,
                    },
                ],
                edges=[{"id": "forward", "source": "first", "target": "second"}],
            )
        row = send(f"/workflows/{workflow['id']}/run")
        final = wait(row["id"])
        assert final["engine"] == "crewai.workflow/1"
        messages = [
            item for item in client.get(f"/projects/{project}/messages").json() if item["parent"] == row["id"]
        ]
        assert len(messages) == 1 and messages[0]["agent"] == source
        assert messages[0]["recipients"] == [recipient] and messages[0]["delivery"][recipient] == "processed"
        outputs = {key: wait(item["run"])["result"] for key, item in final["nodes"].items()}
        assert outputs["first"] and outputs["second"]
        assert client.get(f"/memory?project={project}").json() == []
        print(
            json.dumps(
                {
                    "model_latency_ms": model_result["milliseconds"],
                    "workflow": final["id"],
                    "state": final["status"],
                    "handoff": messages[0]["trace_id"],
                    "outputs": outputs,
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
