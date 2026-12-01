"""Offline synthetic QR sample, or an explicitly supplied exported draft snapshot.

No profile, journal, credentials or network. All built-in data is fictitious.
This script does NOT call prepare/issue or persist an authorization.
Missing emission place stays explicitly pending; it is never inferred from an address.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import zxingcpp
from PIL import Image
from pypdf import PdfReader

from arca_codex.authorization import make_authorization
from arca_codex.models import Invoice, digest
from arca_codex.pdf import render_invoice


def simulated_authorization(summary):
    inv = Invoice.model_validate(summary["invoice"])
    reply = {
        "FeCabResp": {
            "Cuit": summary["issuer"]["cuit"],
            "PtoVta": summary["point_of_sale"],
            "CbteTipo": inv.voucher_type,
            "CantReg": 1,
            "Resultado": "A",
        },
        "FeDetResp": {
            "FECAEDetResponse": {
                "Concepto": inv.detail(summary["number"])["Concepto"],
                "DocTipo": 80,
                "DocNro": inv.recipient_cuit,
                "CbteDesde": summary["number"],
                "CbteHasta": summary["number"],
                "CbteFch": inv.invoice_date.strftime("%Y%m%d"),
                "Resultado": "A",
                "CAE": "12345678901234",
                "CAEFchVto": (inv.invoice_date + timedelta(days=10)).strftime("%Y%m%d"),
            }
        },
    }
    return {**make_authorization(summary, reply), "simulated": True}


def synthetic_snapshot():
    """Check-digit-valid identifiers for fixtures; no actual taxpayer or bank account."""
    invoice = Invoice(
        voucher_type=211,
        recipient_cuit="30712345671",
        recipient_name="CLIENTE FICTICIO SA",
        recipient_address="Domicilio ficticio 456",
        recipient_iva_id=1,
        recipient_iva_label="IVA Responsable Inscripto",
        total="123456.78",
        invoice_date="2026-10-16",
        service_from="2026-09-01",
        service_to="2026-09-30",
        due_date="2026-11-16",
        description="MUESTRA TÉCNICA - servicio ficticio",
        sale_condition="Transferencia bancaria",
        commercial_reference="DEMO-FCE-001",
        cbu="0000000000000000000000",
        transfer="SCA",
    )
    summary = {
        "environment": "homologacion",
        "point_of_sale": 2,
        "number": 8,
        "issuer": {
            "cuit": "20123456786",
            "name": "EMISOR FICTICIO",
            "address": "Domicilio ficticio 123",
            "gross_income_registration": "Exento",
            "activity_start": "2024-01-01",
        },
        "invoice": invoice.model_dump(mode="json"),
    }
    return {"draft_id": "synthetic-demo-not-persisted", "state": "prepared", "summary": summary}


def product_snapshot(kind):
    """Two domestic articles, one VAT rate. Never load a taxpayer profile."""
    snap = synthetic_snapshot()
    summary = snap["summary"]
    summary["issuer"]["tax_regime"] = "responsable_inscripto"
    summary["issuer"]["gross_income_registration"] = "Inscripción ficticia"
    inv = summary["invoice"]
    for key in ("service_from", "service_to", "due_date", "cbu", "transfer"):
        del inv[key]
    is_a = kind == "A"
    inv.update(
        voucher_type=1 if is_a else 6,
        recipient_iva_id=1 if is_a else 5,
        recipient_iva_label="IVA Responsable Inscripto" if is_a else "Consumidor Final",
        recipient_name="CLIENTE FICTICIO",
        description="Pedido de muestra",
        commercial_reference="DEMO-ART",
        net_amount="1600.00",
        vat_id=5,
        vat_amount="336.00",
        total="1936.00",
        product={
            "ordinary_sale_confirmed": True,
            "sale_id": "PED-DEMO-" + kind,
            "items": [
                {
                    "description": "Caja chica",
                    "quantity": 3,
                    "unit_price": "200.00" if is_a else "242.00",
                },
                {
                    "description": "Caja grande",
                    "quantity": 2,
                    "unit_price": "500.00" if is_a else "605.00",
                },
            ],
        },
    )
    summary["invoice"] = Invoice.model_validate(inv).model_dump(mode="json")
    return snap


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "snapshot", type=Path, nargs="?", help="Copia local opcional; nunca publicar"
    )
    parser.add_argument("--output-dir", type=Path, default=Path("output/pdf"))
    parser.add_argument("--emission-place", help="Solo si fue confirmado por el usuario")
    parser.add_argument("--productos", choices=("A", "B"), help="Muestra offline con dos artículos")
    args = parser.parse_args()
    if args.snapshot and args.productos:
        parser.error("Usar un snapshot o --productos, no ambos")
    original = args.snapshot.read_bytes() if args.snapshot else None
    snapshot = json.loads(original) if original is not None else synthetic_snapshot()
    if args.productos:
        snapshot = product_snapshot(args.productos)
    emission_place = args.emission_place
    if not args.snapshot and not emission_place:
        emission_place = "Localidad ficticia de prueba"
    summary = snapshot["summary"]
    if summary["environment"] != "homologacion" or snapshot["state"] != "prepared":
        raise ValueError("Solo se admite una copia de un borrador preparado en homologación")
    identity = digest(summary)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"demo-productos-{args.productos}" if args.productos else "demo-fce"
    draft = args.output_dir / f"{prefix}-borrador.pdf"
    sample = args.output_dir / f"{prefix}-muestra-qr.pdf"
    render_invoice(summary, None, draft, emission_place=emission_place)
    result = simulated_authorization(summary)
    render_invoice(summary, result, sample, emission_place=emission_place, technical_sample=True)
    renderer = shutil.which("pdftoppm")
    if not renderer:
        raise RuntimeError("Instalar Poppler: se requiere renderizar antes de validar el QR")
    checks = {}
    for pdf in (draft, sample):
        reader = PdfReader(pdf)
        codes = []
        for i, page in enumerate(reader.pages, 1):
            stem = pdf.stem if len(reader.pages) == 1 else f"{pdf.stem}-hoja-{i}"
            image_path = args.output_dir / stem
            subprocess.run(
                [
                    renderer,
                    "-png",
                    "-r",
                    "180",
                    "-f",
                    str(i),
                    "-l",
                    str(i),
                    "-singlefile",
                    str(pdf),
                    str(image_path),
                ],
                check=True,
                capture_output=True,
            )
            with Image.open(image_path.with_suffix(".png")) as image:
                codes.extend(zxingcpp.read_barcodes(image))
            assert "SIN VALIDEZ FISCAL" in page.extract_text()
        text = "\n".join(page.extract_text() for page in reader.pages)
        assert f"Comprobante: {summary['number']:08d}" in text
        if pdf == draft:
            assert not codes and "CAE:" not in text
            checks["draft_without_cae_or_qr"] = True
            continue
        assert len(codes) == 1
        link = urlparse(codes[0].text)
        assert link.scheme == "https" and link.netloc == "www.arca.gob.ar"
        assert link.path == "/fe/qr/"
        data = json.loads(base64_decode(parse_qs(link.query)["p"][0]), parse_float=Decimal)
        expected = {
            "ver": 1,
            "fecha": summary["invoice"]["invoice_date"],
            "cuit": int(summary["issuer"]["cuit"]),
            "ptoVta": summary["point_of_sale"],
            "tipoCmp": summary["invoice"]["voucher_type"],
            "nroCmp": summary["number"],
            "importe": Decimal(summary["invoice"]["total"]),
            "moneda": "PES",
            "ctz": 1,
            "tipoDocRec": 80,
            "nroDocRec": int(summary["invoice"]["recipient_cuit"]),
            "tipoCodAut": "E",
            "codAut": int(result["cae"]),
        }
        assert data == expected
        assert isinstance(data["importe"], Decimal)
        assert all(
            type(data[k]) is int
            for k in (
                "ver",
                "cuit",
                "ptoVta",
                "tipoCmp",
                "nroCmp",
                "ctz",
                "tipoDocRec",
                "nroDocRec",
                "codAut",
            )
        )
        checks.update(
            qr_decoded_from_render=True, official_schema_matches=True, all_sample_fields_match=True
        )
    if args.snapshot:
        assert args.snapshot.read_bytes() == original
    assert digest(summary) == identity
    checks.update(
        snapshot_unchanged=True,
        draft_id=snapshot["draft_id"],
        summary_hash=identity,
        simulated_authorization=True,
        emission_place=emission_place,
        emission_place_pending=not bool(emission_place),
        synthetic_input=not bool(args.snapshot),
        checked_on=date.today().isoformat(),
    )
    report = args.output_dir / (
        f"verificacion-qr-{args.productos}.json" if args.productos else "verificacion-qr.json"
    )
    report.write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    print(sample.resolve())


def base64_decode(value):
    import base64

    return base64.b64decode(value, validate=True)


if __name__ == "__main__":
    main()
