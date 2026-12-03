# ruff: noqa: F811
from platform_app.db import DATA, Session, put
from test_platform import client, post  # noqa: F401


def test_workspace_lifecycle_and_storage_boundaries(client):
    space = post(client, "/workspaces", name="待整理")
    key = space["id"]
    base = "/workspaces/" + key
    headers = {"X-Workspace": key}
    assert client.patch(base, json={"name": "资料组"}).is_success
    model = client.post("/models", headers=headers, json={"name": "测试", "model": "example"}).json()
    person = client.post("/agents", headers=headers, json={"name": "编辑", "connection": model["id"]}).json()
    assert person["role"] == "AI 助手" and person["tools"] == [] and "limits" not in person
    assert client.get(base + "/impact", headers={"X-Workspace": "another"}).status_code == 403
    work = client.post(
        "/runs", headers=headers, json={"agent": person["id"], "title": "草拟", "instruction": "整理"}
    ).json()
    assert client.patch(base, json={"archived": True}).status_code == 409
    assert client.request("DELETE", base, json={"name": "资料组"}).status_code == 409
    assert client.post("/runs/" + work["id"] + "/control/cancel", headers=headers).is_success
    assert client.patch(base, json={"archived": True}).is_success
    assert key not in [r["id"] for r in client.get("/workspaces").json()]
    assert client.get("/agents", headers=headers).status_code == 404
    assert client.patch(base, json={"archived": False}).is_success
    assert client.get("/agents", headers=headers).json()[0]["id"] == person["id"]
    artifact = client.post("/artifacts", headers=headers, files={"file": ("note.txt", b"keep")}).json()
    root = DATA / "artifacts" / key
    stamp = DATA / "vectors" / key / "test" / "indexed-versions"
    stamp.parent.mkdir(parents=True)
    stamp.write_text("digest")
    impact = client.get(base + "/impact").json()
    assert impact["cache"] == 1 and impact["counts"]["artifact"] == 1 and impact["path"] == str(root)
    assert client.post(base + "/clean").json()["removed"] == 1
    assert not stamp.exists() and (root / artifact["id"]).read_bytes() == b"keep"
    assert client.request("DELETE", base, json={"name": "资料组", "files_path": str(DATA)}).status_code == 422
    assert client.request("DELETE", base, json={"name": "错误名称"}).status_code == 409
    assert client.request("DELETE", base, json={"name": "资料组"}).is_success
    assert (root / artifact["id"]).read_bytes() == b"keep"
    assert client.get("/agents", headers=headers).status_code == 404


def test_permanent_delete_rejects_alias_and_preserves_uncatalogued_files(client, tmp_path):
    space = post(client, "/workspaces", name="文件空间")
    key = space["id"]
    base = "/workspaces/" + key
    with Session.begin() as db:
        file_id = put(db, key, "artifact", {"name": "交付"}).id
    root = DATA / "artifacts" / key
    root.mkdir(parents=True, exist_ok=True)
    other = tmp_path / "other"
    other.write_text("keep")
    target = root / file_id
    target.symlink_to(other)
    value = {"name": "文件空间", "files_path": str(root)}
    assert client.request("DELETE", base, json=value).status_code == 409
    assert other.read_text() == "keep"
    target.unlink()
    target.write_text("delivery")
    (root / "unlisted").write_text("keep")
    assert client.request("DELETE", base, json=value).is_success
    assert not target.exists() and (root / "unlisted").read_text() == "keep"


def test_conversation_lifecycle_and_default_model(client):
    model = post(client, "/models", name="连接", model="example")
    assert client.put("/models/" + model["id"] + "/default").is_success
    assert next(r for r in client.get("/models").json() if r["id"] == model["id"])["default"]
    agent = post(client, "/agents", name="员工", connection=model["id"])
    conv = post(client, "/conversations", name="初稿", agent=agent["id"])
    base = "/conversations/" + conv["id"]
    assert client.patch(base, json={"name": "提纲", "agent": agent["id"]}).json()["name"] == "提纲"
    assert client.patch(base, json={"name": "无权", "agent": "other"}).status_code == 404
    other = post(client, "/workspaces", name="另一个工作空间")
    assert client.delete(base, headers={"X-Workspace": other["id"]}).status_code == 404
    run = post(
        client, "/runs", title="整理", instruction="列出要点", agent=agent["id"], conversation=conv["id"]
    )
    assert client.delete(base).status_code == 409
    assert client.delete("/agents/" + agent["id"]).status_code == 409
    assert client.post("/runs/" + run["id"] + "/control/cancel").is_success
    assert client.delete(base).is_success
    assert client.delete("/agents/" + agent["id"]).is_success
    assert client.get("/runs/" + run["id"]).is_success
