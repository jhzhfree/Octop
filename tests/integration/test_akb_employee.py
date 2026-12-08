from octop.infra.knowledge.external.adapters import akb_employee


async def test_connection_catalog_uses_authenticated_employee(env, monkeypatch):
    client, server, admin = env
    user_id = (await client.get("/api/auth/me", headers=admin)).json()["id"]
    endpoint = "https://akb.example"
    monkeypatch.setenv("OCTOP_AKB_EMPLOYEE_ENDPOINT", endpoint)
    monkeypatch.setenv("OCTOP_AKB_IDENTITY_ENABLED", "true")

    def sign(identity):
        assert identity.user_id == str(user_id)
        return "employee-assertion"

    async def catalog(url, *, headers, **kwargs):
        assert url == endpoint + "/api/v1/external/employee/bases"
        assert headers["X-Octop-Identity"] == "employee-assertion"
        return {"data": [{"knowledgeBaseId": "KB_A", "name": "采购制度"}]}

    monkeypatch.setattr(akb_employee, "issue_assertion", sign)
    monkeypatch.setattr(akb_employee, "get_json", catalog)
    root = "/api/external-knowledge/connections"
    connection = await client.post(
        root,
        headers=admin,
        json={
            "display_name": "Employee AKB",
            "kind": "akb-employee",
            "endpoint": endpoint,
            "auth_type": "service",
            "api_key": "fixture",
        },
    )
    assert connection.status_code in (200, 201), connection.text
    path = f"{root}/{connection.json()['connection_id']}"
    response = await client.get(path + "/refs", headers=admin)
    assert response.json() == {"refs": [{"ref": "KB_A", "name": "采购制度", "description": ""}]}
    assert (await client.post(path + "/probe", headers=admin)).json()["ok"]
