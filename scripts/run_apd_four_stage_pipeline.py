"""P22 - CLI runner for the APD four-stage accounting pipeline."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from schemas.folder_state_schema import (
    SUPPORTED_COMPANY_IDS,
    normalize_company_id,
)
from services.apd_four_stage_pipeline import (
    DEFAULT_TENANT,
    DEFAULT_YEAR,
    STAGE_NAMES,
    ApdFourStagePipeline,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", default=DEFAULT_TENANT)
    parser.add_argument(
        "--company",
        default=None,
        help=f"Identifiant société canonique ({', '.join(SUPPORTED_COMPANY_IDS)}).",
    )
    parser.add_argument(
        "--all-companies",
        action="store_true",
        help="Exécute le pipeline pour les 4 entités configurées.",
    )
    parser.add_argument("--root", default=None)
    parser.add_argument("--db", default=None)
    parser.add_argument("--export-dir", default=None)
    parser.add_argument("--year", type=int, default=DEFAULT_YEAR)
    parser.add_argument("--stage", type=int, action="append", default=[])
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--pause", type=float, default=0.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    selected = args.stage or ([1, 2, 3, 4] if args.all or not args.stage else [])
    if not selected:
        selected = [1, 2, 3, 4]
    targets: tuple[tuple[str, str], ...]
    if args.all_companies:
        targets = tuple((cid, cid) for cid in SUPPORTED_COMPANY_IDS)
    else:
        company_id = normalize_company_id(args.company or args.tenant)
        tenant = args.company if args.company is not None else args.tenant
        targets = ((tenant, company_id),)
    for tenant, company_id in targets:
        pipeline = ApdFourStagePipeline(
            tenant,
            company_id=company_id,
            root=args.root,
            db_path=args.db,
            export_dir=args.export_dir,
            year=args.year,
        )
        reports = pipeline.run_all(
            stages=selected,
            pause=(
                (lambda _stage: __import__("time").sleep(args.pause))
                if args.pause > 0
                else None
            ),
        )
        print(f"=== Société : {pipeline.company_id} (tenant={pipeline.tenant_id}) ===")
        for report in reports:
            print(f"Étape {report.stage} - {STAGE_NAMES[report.stage]} : {report.status}")
            print(
                f"  traitées={report.processed} validées={report.validated} "
                f"en_attente={report.pending} déplacées={report.moved} "
                f"ofx={report.imported_ofx} rapprochées={report.reconciled}"
            )
            for message in report.messages:
                print(f"  - {message}")
            for path in report.workbooks:
                print(f"  classeur: {path}")
        print(f"Tableau de bord : {pipeline.readable_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
