"""Local choices identify a fixed MCP connection. A choice is not an authorization."""

import os
from pathlib import Path

from .models import Profile, digest
from .storage import load_profile


def public_profile(profile: Profile) -> dict:
    return {
        "issuer_name": profile.issuer.name,
        "issuer_cuit": profile.issuer.cuit,
        "environment": profile.environment,
        "point_of_sale": profile.point_of_sale,
        "tax_regime": profile.issuer.tax_regime,
        "production_enabled": profile.production_enabled,
        "certificate_cuit": profile.certificate_cuit or profile.issuer.cuit,
        "delegation_confirmed": profile.delegation_confirmed,
        "ordinary_a_authorized": profile.ordinary_a_authorized,
    }


def profile_id(root: Path, profile: Profile) -> str:
    # Different private journals may represent the exact same CUIT, POS and environment.
    return digest(
        {"root": os.path.normcase(str(root.resolve())), "issuer": public_profile(profile)}
    )


def list_profiles():
    base = (
        Path(os.environ.get("ARCA_CODEX_HOME", Path.home() / ".arca-codex")).expanduser().resolve()
    )
    active = os.environ.get("ARCA_CODEX_PROFILE")
    active_path = base / "profiles" / active if active else base
    out = []
    for path in [base, *sorted((base / "profiles").glob("*"))]:
        config = path / "profile.json"
        if path.resolve() != path or config.is_symlink() or not config.is_file():
            continue
        try:
            profile = load_profile(path)
        except (OSError, ValueError):
            # One incomplete profile must not prevent selection of the other issuers.
            out.append({"name": "default" if path == base else path.name, "configured": False})
            continue
        out.append(
            {
                "name": "default" if path == base else path.name,
                "configured": True,
                "profile_id": profile_id(path, profile),
                "current_connection": path == active_path,
                **public_profile(profile),
            }
        )
    return out


def selection_for(root: Path, profile: Profile, choice: str) -> dict:
    key = profile_id(root, profile)
    if choice != key:
        raise ValueError(
            "El perfil elegido no corresponde a esta conexión o cambió. "
            "Usá list_billing_profiles en las conexiones disponibles y elegí la del emisor; "
            "no se cambió ningún perfil."
        )
    return {"issuer_selection": digest({"selected": key}), **public_profile(profile)}


def check_selection(root: Path, profile: Profile, selection: str) -> None:
    if selection != digest({"selected": profile_id(root, profile)}):
        raise ValueError(
            "Selección de emisor incorrecta o desactualizada. Volvé a elegir quién factura."
        )
