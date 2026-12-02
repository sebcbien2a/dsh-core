"""Multi-company (4 entities) and OneDrive APD_COMPTA_PARTAGE routing tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from schemas.folder_state_schema import (
    COMPANY_REGISTRY,
    SUPPORTED_COMPANY_IDS,
    normalize_company_id,
    resolve_company_entity,
)
from services.apd_four_stage_pipeline import (
    UNIFIED_TENANT_PREPARATION,
    ApdFourStagePipeline,
)
from services.folder_tree_service import ensure_all_company_trees
from services.onedrive_accounting_bridge_service import (
    EXPERT_DIR_NAME,
    PILOTAGE_DIR_NAME,
    READABLE_FILENAME,
    SHARED_DIR_NAME,
    TABLEAUX_COMPTABLES_DIR_NAME,
    TIER_REFERENCE_FILENAME,
    OneDriveAccountingBridge,
    ensure_all_companies_onedrive_structure,
    pull_from_onedrive,
)
from services.sqlite_accounting_store import SqliteAccountingStore


def test_four_canonical_companies_registered():
    assert SUPPORTED_COMPANY_IDS == (
        "HOLDING_APD",
        "SAS_APD",
        "SCI_APD",
        "SAS_RPD",
    )
    assert tuple(COMPANY_REGISTRY.keys()) == SUPPORTED_COMPANY_IDS
    assert COMPANY_REGISTRY["SAS_APD"].vat_subject is True
    assert COMPANY_REGISTRY["SAS_APD"].siren == "810908392"
    assert COMPANY_REGISTRY["SCI_APD"].vat_subject is False
    assert COMPANY_REGISTRY["HOLDING_APD"].active is True
    assert COMPANY_REGISTRY["SAS_RPD"].active is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("APD", "SAS_APD"),
        ("apd", "SAS_APD"),
        ("COMP_001", "SAS_APD"),
        ("COMP_001_APD", "SAS_APD"),
        ("SAS_APD", "SAS_APD"),
        ("HOLDING_APD", "HOLDING_APD"),
        ("COMP_004", "HOLDING_APD"),
        ("SCI_APD", "SCI_APD"),
        ("COMP_003", "SCI_APD"),
        ("SAS_RPD", "SAS_RPD"),
        ("RPD", "SAS_RPD"),
        ("PRD", "SAS_RPD"),
        ("COMP_002", "SAS_RPD"),
    ],
)
def test_company_aliases_resolve_canonically(raw: str, expected: str):
    entity = resolve_company_entity(raw)
    assert entity is not None
    assert entity.company_id == expected
    assert normalize_company_id(raw, allow_custom=False) == expected


def test_normalize_company_id_handles_custom_and_strict_modes():
    assert normalize_company_id("CLIENT_01", allow_custom=True) == "CLIENT_01"
    with pytest.raises(ValueError, match="Unknown company_id"):
        normalize_company_id("CLIENT_01", allow_custom=False)


def test_ensure_all_company_trees_creates_four_isolated_trees(tmp_path: Path):
    flow_root = tmp_path / "document_flow"
    trees = ensure_all_company_trees(flow_root)
    assert tuple(trees.keys()) == SUPPORTED_COMPANY_IDS
    for company_id, tree in trees.items():
        assert (flow_root / company_id / "00_INBOX").is_dir()
        assert (flow_root / company_id / "02_A_COMPLETER").is_dir()
        assert (flow_root / company_id / "03_VALIDE_PRET_FEC").is_dir()
        assert (flow_root / company_id / "04_EXPORT_COMPTA").is_dir()
        assert tree.tenant_id == company_id


def test_sqlite_store_isolates_all_four_companies(tmp_path: Path):
    store = SqliteAccountingStore(tmp_path / "accounting.sqlite3")
    for idx, company_id in enumerate(SUPPORTED_COMPANY_IDS, start=1):
        store.add_line(
            company_id,
            f"L-{idx}",
            {
                "operation_date": f"2026-03-0{idx}",
                "label": f"Facture {company_id}",
                "debit_amount": f"{idx * 100}.00",
                "counterparty": f"FOURNISSEUR_{company_id}",
            },
        )

    for idx, company_id in enumerate(SUPPORTED_COMPANY_IDS, start=1):
        lines, total = store.list_lines(company_id)
        assert total == 1
        assert len(lines) == 1
        assert lines[0]["line_id"] == f"L-{idx}"
        assert lines[0]["counterparty"] == f"FOURNISSEUR_{company_id}"


def test_onedrive_shared_routing_isolates_pilotage_and_expert_per_company(
    tmp_path: Path,
):
    flow_root = tmp_path / "document_flow"
    onedrive_root = tmp_path / "OneDrive"
    onedrive_root.mkdir()

    created = ensure_all_companies_onedrive_structure(onedrive_root)
    assert tuple(created.keys()) == SUPPORTED_COMPANY_IDS

    for company_id in SUPPORTED_COMPANY_IDS:
        pilotage, expert = created[company_id]
        expected_base = onedrive_root / SHARED_DIR_NAME / company_id
        assert pilotage == expected_base / PILOTAGE_DIR_NAME
        assert expert == expected_base / EXPERT_DIR_NAME
        assert pilotage.is_dir()
        assert expert.is_dir()

        bridge = OneDriveAccountingBridge(
            company_id,
            root=flow_root,
            onedrive_dir=onedrive_root,
            enabled=True,
        )
        assert bridge.direct_mode is False
        assert bridge.company_id == company_id
        assert bridge.shared_root == onedrive_root / SHARED_DIR_NAME
        assert bridge.shared_dir == expected_base
        assert bridge.pilotage_dir == pilotage
        assert bridge.expert_dir == expert

        # Write distinct director file per company and push/pull without collision
        local_readable = (
            flow_root / company_id / "02_A_COMPLETER" / READABLE_FILENAME
        )
        local_readable.write_bytes(f"local-{company_id}".encode("utf-8"))
        pushed = bridge.push_director_files()
        assert (pilotage / READABLE_FILENAME) in pushed
        assert (pilotage / READABLE_FILENAME).read_bytes() == (
            f"local-{company_id}".encode("utf-8")
        )

        # Remote edit on company's OneDrive wins on pull without touching siblings
        remote_file = pilotage / READABLE_FILENAME
        remote_file.write_bytes(f"remote-{company_id}".encode("utf-8"))
        os.utime(remote_file, (2_000_000_100, 2_000_000_100))
        pulled = pull_from_onedrive(
            company_id, root=flow_root, onedrive_dir=onedrive_root
        )
        assert local_readable in pulled
        assert local_readable.read_bytes() == (
            f"remote-{company_id}".encode("utf-8")
        )


def test_onedrive_bridge_accepts_apd_compta_partage_directly_without_doubling(
    tmp_path: Path,
):
    flow_root = tmp_path / "document_flow"
    partage = tmp_path / "OneDrive" / SHARED_DIR_NAME
    partage.mkdir(parents=True)

    # Legacy tenant_id "APD" routes cleanly into SAS_APD under APD_COMPTA_PARTAGE
    bridge = OneDriveAccountingBridge(
        "APD",
        root=flow_root,
        onedrive_dir=partage,
        enabled=True,
    )
    assert bridge.direct_mode is False
    assert bridge.company_id == "SAS_APD"
    assert bridge.shared_root == partage
    assert bridge.shared_dir == partage / "SAS_APD"
    assert bridge.pilotage_dir == partage / "SAS_APD" / PILOTAGE_DIR_NAME
    assert bridge.expert_dir == partage / "SAS_APD" / EXPERT_DIR_NAME


def test_onedrive_bridge_keeps_legacy_tableaux_comptables_direct_mode(
    tmp_path: Path,
):
    flow_root = tmp_path / "document_flow"
    direct = tmp_path / "OneDrive" / "Compta_APD" / TABLEAUX_COMPTABLES_DIR_NAME
    direct.mkdir(parents=True)

    bridge = OneDriveAccountingBridge(
        "APD",
        root=flow_root,
        onedrive_dir=direct,
        enabled=True,
    )
    assert bridge.direct_mode is True
    assert bridge.shared_dir == direct
    assert bridge.pilotage_dir == direct
    assert bridge.expert_dir == direct


def test_four_stage_pipeline_prepares_all_four_companies(tmp_path: Path):
    assert UNIFIED_TENANT_PREPARATION == SUPPORTED_COMPANY_IDS
    flow_root = tmp_path / "document_flow"
    pipeline = ApdFourStagePipeline(
        "APD",
        root=flow_root,
        db_path=tmp_path / "acc.sqlite3",
        enable_tier_workflow=False,
    )
    assert pipeline.tenant_id == "APD"
    assert pipeline.company_id == "SAS_APD"
    for company_id in SUPPORTED_COMPANY_IDS:
        assert (flow_root / company_id / "00_INBOX").is_dir()
        assert (flow_root / company_id / "04_EXPORT_COMPTA").is_dir()

    # Check direct pipeline instantiation with SAS_RPD (future company)
    rpd = ApdFourStagePipeline(
        "SAS_RPD",
        root=flow_root,
        db_path=tmp_path / "acc.sqlite3",
        enable_tier_workflow=False,
    )
    assert rpd.tenant_id == "SAS_RPD"
    assert rpd.company_id == "SAS_RPD"
    assert (flow_root / "SAS_RPD" / "02_A_COMPLETER").is_dir()


def test_four_stage_pipeline_pulls_from_onedrive_first():
    import inspect

    stage_lines = [
        line.strip()
        for line in inspect.getsource(ApdFourStagePipeline.run_stage).splitlines()
    ]
    assert stage_lines.index("self.pull_from_onedrive()") < stage_lines.index(
        "if stage not in STAGE_NAMES:"
    )
    all_lines = [
        line.strip()
        for line in inspect.getsource(ApdFourStagePipeline.run_all).splitlines()
    ]
    assert all_lines.index("self.pull_from_onedrive()") < all_lines.index(
        "reports: list[StageReport] = []"
    )
