#!/usr/bin/env python3
"""Initialize, validate, and sync locked evaluation rubrics into gt_formatted."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from format_gt import (
    DEFAULT_OUT_ROOT,
    REPO_ROOT,
    SCHEMA_VERSION,
    save_json_atomic,
    sha256_file,
    update_dataset_index,
)

DEFAULT_RUBRIC_ROOT = REPO_ROOT / "benchmark" / "rubrics"
DEFAULT_TAXONOMY_PATH = REPO_ROOT / "benchmark" / "schemas" / "phase_taxonomy.json"

REQUIRED_SLOT_KEYS = ("step_intent", "anatomy", "instruments", "actions_findings")
VALID_HALLUCINATION_TYPES = {
    "anatomical_confusion",
    "action_instrument_fabrication",
    "complication_fabrication",
}


def load_taxonomy(taxonomy_path: Path = DEFAULT_TAXONOMY_PATH) -> dict[str, object]:
    """Load the standard phase taxonomy configuration."""
    if not taxonomy_path.is_file():
        raise FileNotFoundError(f"Missing phase taxonomy file: {taxonomy_path}")
    return json.loads(taxonomy_path.read_text(encoding="utf-8"))


def validate_rubric_against_case(
    rubric: dict[str, object],
    gt_case: dict[str, object],
    taxonomy: dict[str, object],
    require_locked: bool = True,
) -> tuple[list[str], int]:
    """Validate rubric schema, taxonomy codes, and 1-to-1 alignment with gt_case.json."""
    errors: list[str] = []
    case_id = gt_case["case_id"]
    if rubric.get("case_id") != case_id:
        errors.append(f"Rubric case_id {rubric.get('case_id')!r} != {case_id!r}")
    if require_locked and rubric.get("locked") is not True:
        errors.append(f"Rubric for {case_id} is not locked (locked={rubric.get('locked')!r})")
    if rubric.get("raw_excel_sha256") != gt_case.get("raw_excel_sha256"):
        errors.append("Rubric raw_excel_sha256 mismatches gt_case.json")

    proc_code = rubric.get("procedure_code")
    procedures = taxonomy.get("procedures", {})
    if proc_code not in procedures:
        errors.append(f"Unknown procedure_code {proc_code!r} not in phase_taxonomy.json")
        valid_phase_codes: set[str] = set()
    else:
        valid_phase_codes = {p["code"] for p in procedures[proc_code]["phases"]}

    gt_phases = gt_case.get("phases", [])
    r_phases = rubric.get("phases", [])
    if len(r_phases) != len(gt_phases):
        errors.append(f"Rubric phase count {len(r_phases)} != gt_case phase count {len(gt_phases)}")
        return errors, 0

    total_items = 0
    for gt_ph, r_ph in zip(gt_phases, r_phases):
        p_id = gt_ph["phase_id"]
        if r_ph.get("phase_id") != p_id:
            errors.append(f"Phase ID mismatch: {r_ph.get('phase_id')!r} != {p_id!r}")
        if r_ph.get("global_seq") != gt_ph.get("global_seq"):
            errors.append(f"{p_id}: global_seq mismatch")
        if r_ph.get("video_id") != gt_ph.get("video_id"):
            errors.append(f"{p_id}: video_id mismatch")
        if r_ph.get("raw_phase_name_zh") != gt_ph.get("phase_name_zh"):
            errors.append(f"{p_id}: raw_phase_name_zh mismatch")
        if r_ph.get("raw_note_zh") != gt_ph.get("note_zh"):
            errors.append(f"{p_id}: raw_note_zh mismatch")
        if valid_phase_codes and r_ph.get("standard_phase_code") not in valid_phase_codes:
            errors.append(
                f"{p_id}: invalid standard_phase_code {r_ph.get('standard_phase_code')!r}"
            )

        slots = r_ph.get("slots")
        if not isinstance(slots, dict) or set(slots.keys()) != set(REQUIRED_SLOT_KEYS):
            errors.append(f"{p_id}: slots keys must be exact {REQUIRED_SLOT_KEYS}")
            continue
        if not isinstance(slots["step_intent"], list) or len(slots["step_intent"]) < 1:
            errors.append(f"{p_id}: slots.step_intent must contain at least 1 item")

        seen_item_ids: set[str] = set()
        for slot_name in REQUIRED_SLOT_KEYS:
            items = slots[slot_name]
            if not isinstance(items, list):
                errors.append(f"{p_id}: slots.{slot_name} must be a list")
                continue
            for item in items:
                item_id = item.get("item_id")
                if not isinstance(item_id, str) or not item_id.strip():
                    errors.append(f"{p_id}.{slot_name}: missing item_id")
                elif item_id in seen_item_ids:
                    errors.append(f"{p_id}: duplicate item_id {item_id!r}")
                else:
                    seen_item_ids.add(item_id)
                exact = item.get("exact_1_0")
                if not isinstance(exact, str) or not exact.strip():
                    errors.append(f"{p_id}.{item_id}: exact_1_0 must be a non-empty string")
                partial = item.get("partial_0_5")
                if partial is not None and (not isinstance(partial, str) or not partial.strip()):
                    errors.append(f"{p_id}.{item_id}: partial_0_5 must be null or non-empty string")
                total_items += 1

        rules = r_ph.get("hallucination_rules")
        if not isinstance(rules, list) or len(rules) < 1:
            errors.append(f"{p_id}: hallucination_rules must be a non-empty list")
        else:
            seen_rule_ids: set[str] = set()
            for rule in rules:
                rid = rule.get("rule_id")
                if not isinstance(rid, str) or not rid.strip() or rid in seen_rule_ids:
                    errors.append(f"{p_id}: invalid or duplicate hallucination rule_id {rid!r}")
                else:
                    seen_rule_ids.add(rid)
                if rule.get("type") not in VALID_HALLUCINATION_TYPES:
                    errors.append(f"{p_id}.{rid}: invalid hallucination type {rule.get('type')!r}")
                if not isinstance(rule.get("desc"), str) or not rule["desc"].strip():
                    errors.append(f"{p_id}.{rid}: hallucination desc must be non-empty string")

    return errors, total_items


def init_rubric_draft(
    case_id: str,
    procedure_code: str,
    out_root: Path,
    rubric_root: Path,
    taxonomy_path: Path,
    force: bool = False,
) -> Path:
    """Create an unlocked draft rubric skeleton from gt_formatted/<case_id>/gt_case.json."""
    taxonomy = load_taxonomy(taxonomy_path)
    if procedure_code not in taxonomy.get("procedures", {}):
        raise ValueError(f"Unknown procedure_code: {procedure_code}")

    gt_case_path = out_root / case_id / "gt_case.json"
    if not gt_case_path.is_file():
        raise FileNotFoundError(f"Missing formatted gt_case.json: {gt_case_path}")
    gt_case = json.loads(gt_case_path.read_text(encoding="utf-8"))

    rubric_path = rubric_root / f"{case_id}.rubric.json"
    if rubric_path.is_file():
        existing = json.loads(rubric_path.read_text(encoding="utf-8"))
        if existing.get("locked") is True and not force:
            raise RuntimeError(
                f"Refusing to overwrite locked rubric {rubric_path}; pass --force if intentional."
            )
        if not force:
            raise FileExistsError(f"Rubric already exists: {rubric_path}; pass --force to overwrite.")

    draft_phases = [
        {
            "phase_id": ph["phase_id"],
            "global_seq": ph["global_seq"],
            "video_id": ph["video_id"],
            "standard_phase_code": "",
            "raw_phase_name_zh": ph["phase_name_zh"],
            "raw_note_zh": ph["note_zh"],
            "slots": {
                "step_intent": [{"item_id": "S1_1", "exact_1_0": ph["phase_name_zh"], "partial_0_5": None}],
                "anatomy": [],
                "instruments": [],
                "actions_findings": [],
            },
            "hallucination_rules": [
                {"rule_id": "H1", "type": "anatomical_confusion", "desc": "TBD"},
                {"rule_id": "H2", "type": "action_instrument_fabrication", "desc": "TBD"},
                {"rule_id": "H3", "type": "complication_fabrication", "desc": "TBD"},
            ],
        }
        for ph in gt_case["phases"]
    ]
    draft = {
        "schema_version": SCHEMA_VERSION,
        "case_id": case_id,
        "procedure_code": procedure_code,
        "procedure_name_zh": gt_case["procedure_name_zh"],
        "locked": False,
        "raw_excel_sha256": gt_case["raw_excel_sha256"],
        "phases": draft_phases,
    }
    save_json_atomic(rubric_path, draft)
    print(f"[{case_id}] Draft rubric initialized at {rubric_path} ({len(draft_phases)} phases).")
    return rubric_path


def sync_rubric(
    case_id: str,
    out_root: Path,
    rubric_root: Path,
    taxonomy_path: Path,
) -> Path:
    """Validate locked rubric and sync it to gt_formatted/<case_id>/gt_eval_rubric.json."""
    taxonomy = load_taxonomy(taxonomy_path)
    rubric_path = rubric_root / f"{case_id}.rubric.json"
    gt_case_path = out_root / case_id / "gt_case.json"
    if not rubric_path.is_file():
        raise FileNotFoundError(f"Missing source rubric: {rubric_path}")
    if not gt_case_path.is_file():
        raise FileNotFoundError(f"Missing gt_case.json: {gt_case_path}")

    rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    gt_case = json.loads(gt_case_path.read_text(encoding="utf-8"))
    errors, total_items = validate_rubric_against_case(rubric, gt_case, taxonomy, require_locked=True)
    if errors:
        raise ValueError("Rubric validation failed:\n  - " + "\n  - ".join(errors))

    dst_path = out_root / case_id / "gt_eval_rubric.json"
    save_json_atomic(dst_path, rubric)
    index_path = update_dataset_index(out_root)
    print(
        f"[{case_id}] Synced locked rubric ({len(rubric['phases'])} phases, {total_items} items) "
        f"-> {dst_path} (sha256={sha256_file(dst_path)[:12]}...). Updated {index_path}."
    )
    return dst_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage benchmark evaluation rubrics.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--case", help="Case ID (e.g. case_255)")
    target.add_argument("--all", action="store_true", help="Process all cases in --rubric-root")

    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init", action="store_true", help="Initialize unlocked draft rubric")
    mode.add_argument("--sync", action="store_true", help="Validate locked rubric and sync to gt_formatted")

    parser.add_argument("--procedure-code", default="laparoscopic_cholecystectomy")
    parser.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument("--rubric-root", type=Path, default=DEFAULT_RUBRIC_ROOT)
    parser.add_argument("--taxonomy", type=Path, default=DEFAULT_TAXONOMY_PATH)
    parser.add_argument("--force", action="store_true", help="Overwrite existing rubric on --init")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    out_root = args.out_root.resolve()
    rubric_root = args.rubric_root.resolve()
    taxonomy_path = args.taxonomy.resolve()

    if args.all:
        if args.init:
            raise ValueError("--all can only be used with --sync")
        cases = sorted(
            p.name[:-len(".rubric.json")]
            for p in rubric_root.glob("*.rubric.json")
        )
        if not cases:
            raise ValueError(f"No *.rubric.json files found in {rubric_root}")
    else:
        cases = [args.case]

    for case_id in cases:
        if args.init:
            init_rubric_draft(
                case_id=case_id,
                procedure_code=args.procedure_code,
                out_root=out_root,
                rubric_root=rubric_root,
                taxonomy_path=taxonomy_path,
                force=args.force,
            )
        else:
            sync_rubric(
                case_id=case_id,
                out_root=out_root,
                rubric_root=rubric_root,
                taxonomy_path=taxonomy_path,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
