import json

import pytest

from arca_codex import server
from arca_codex.storage import write_private


def install(path, profile):
    write_private(path / "profile.json", profile.model_dump_json().encode())


@pytest.fixture
def choices(tmp_path, monkeypatch, profile):
    monkeypatch.setenv("ARCA_CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("ARCA_CODEX_PROFILE", raising=False)
    install(tmp_path, profile)
    company = profile.model_copy(deep=True)
    company.certificate_cuit = profile.issuer.cuit
    company.issuer.cuit = "30712345671"
    company.issuer.name = "EMPRESA FICTICIA SRL"
    company.issuer.tax_regime = "responsable_inscripto"
    company.delegation_confirmed = True
    install(tmp_path / "profiles" / "empresa", company)
    # A second isolated journal may have the same identity.
    install(tmp_path / "profiles" / "otra", company)
    write_private(tmp_path / "profiles" / "incompleto" / "profile.json", b"{}")
    return {row["name"]: row for row in server.list_billing_profiles()["profiles"]}


def test_menu_and_routing(choices, tmp_path, monkeypatch):
    own, company = choices["default"], choices["empresa"]
    assert own["current_connection"] and not company["current_connection"]
    assert company["issuer_name"] == "EMPRESA FICTICIA SRL"
    assert company["issuer_cuit"] != company["certificate_cuit"] == own["issuer_cuit"]
    assert choices["incompleto"] == {"name": "incompleto", "configured": False}
    assert "certificate_path" not in json.dumps(choices) and str(tmp_path) not in json.dumps(
        choices
    )
    with pytest.raises(ValueError, match="conexión"):
        server.select_billing_profile(company["profile_id"])
    assert server.configuration_status()["issuer_cuit"] == own["issuer_cuit"]
    monkeypatch.setenv("ARCA_CODEX_PROFILE", "empresa")
    selected = server.select_billing_profile(company["profile_id"])
    assert selected["issuer_cuit"] == company["issuer_cuit"]
    assert server.list_billing_profiles()["profiles"] == [
        {**row, "current_connection": row["name"] == "empresa"} if row["configured"] else row
        for row in choices.values()
    ]
    assert (
        server.selected_engine(selected["issuer_selection"]).profile.issuer.cuit
        == company["issuer_cuit"]
    )
    assert not list(tmp_path.rglob("*.sqlite3"))


@pytest.mark.parametrize("operation", ["preview", "prepare", "issue"])
def test_wrong_connection_before_side_effects(choices, tmp_path, monkeypatch, invoice, operation):
    selection = server.select_billing_profile(choices["default"]["profile_id"])["issuer_selection"]
    monkeypatch.setenv("ARCA_CODEX_PROFILE", "empresa")

    def prohibited(*args, **kwargs):
        pytest.fail("A wrong selection reached the billing engine")

    monkeypatch.setattr(server.Engine, operation if operation != "issue" else "emit", prohibited)
    with pytest.raises(ValueError, match="Selección"):
        if operation == "prepare":
            server.prepare_invoice(invoice, "pedido-test", selection)
        elif operation == "preview":
            server.preview_invoice(invoice, selection)
        else:
            server.issue_invoice("otro-borrador", "EMITIR otro-borrador", selection)
    assert not list(tmp_path.rglob("*.sqlite3"))
    assert not list(tmp_path.rglob("*.pdf"))


@pytest.mark.parametrize("change", ["environment", "point_of_sale", "issuer_cuit", "root"])
def test_explicit_selection_cannot_survive_identity_change(choices, tmp_path, monkeypatch, change):
    monkeypatch.setenv("ARCA_CODEX_PROFILE", "empresa")
    e = server.engine()
    selected = server.select_billing_profile(choices["empresa"]["profile_id"])["issuer_selection"]
    if change == "root":
        monkeypatch.setenv("ARCA_CODEX_PROFILE", "otra")
    else:
        if change == "issuer_cuit":
            e.profile.issuer.cuit = choices["default"]["issuer_cuit"]
        elif change == "environment":
            e.profile.environment = "produccion"
        else:
            e.profile.point_of_sale += 1
        install(e.root, e.profile)
    with pytest.raises(ValueError, match="Selección"):
        server.selected_engine(selected)


def test_choose_default_and_prepare_requires_separate_approval(
    choices, profile, arca, invoice, monkeypatch
):
    monkeypatch.setattr(server, "Wsfe", lambda *args: arca)
    selected = server.select_billing_profile(choices["default"]["profile_id"])["issuer_selection"]
    draft = server.prepare_invoice(invoice, "seleccion-001", selected)
    assert draft["state"] == "prepared" and arca.calls == 0
    with pytest.raises(ValueError, match="Confirmación"):
        server.issue_invoice(draft["draft_id"], selected, selected)
    assert arca.calls == 0
    result = server.issue_invoice(
        draft["draft_id"], draft["confirmation"], selected, emission_place="Lugar de prueba"
    )
    assert result["state"] == "authorized" and arca.calls == 1


def test_two_connected_servers_route_choice_without_switching(tmp_path, choices):
    """Two real MCP processes, separate profiles and no ARCA credentials."""
    import asyncio
    import os
    import sys
    from contextlib import AsyncExitStack

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        async with AsyncExitStack() as stack:
            sessions = []
            for name in ("", "empresa"):
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-c", "from arca_codex.server import main; main()"],
                    env={
                        **os.environ,
                        "ARCA_CODEX_HOME": str(tmp_path),
                        "ARCA_CODEX_PROFILE": name,
                    },
                )
                streams = await stack.enter_async_context(stdio_client(params))
                session = await stack.enter_async_context(ClientSession(*streams))
                await session.initialize()
                sessions.append(session)
            menus = await asyncio.gather(
                *(s.call_tool("list_billing_profiles", {}) for s in sessions)
            )
            active = [
                next(p for p in m.structuredContent["profiles"] if p.get("current_connection"))
                for m in menus
            ]
            assert [p["issuer_cuit"] for p in active] == [
                choices[n]["issuer_cuit"] for n in ["default", "empresa"]
            ]
            args = {"profile_id": active[1]["profile_id"]}
            wrong, right = await asyncio.gather(
                *(s.call_tool("select_billing_profile", args) for s in sessions)
            )
            assert wrong.isError and not right.isError
            assert right.structuredContent["issuer_cuit"] == active[1]["issuer_cuit"]
            assert not list(tmp_path.rglob("*.sqlite3"))

    asyncio.run(run())
