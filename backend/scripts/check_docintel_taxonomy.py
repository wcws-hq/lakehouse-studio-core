#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the reserved unknown label of Document Intelligence taxonomies. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_docintel_taxonomy.py

Runs in-process against a throwaway LAKEHOUSE_HOME (no workspace data is touched). It checks that:

  validation   the unknown label of a taxonomy must not be one of its labels (any case, leaf or group), so a catch-all `other` is an ordinary label; the default unknown label
               is `unknown`; a policy that does not use the label (review, drop) accepts any labels
  outcome      a document that lands on the label `other` is classified `other` and is not unknown; one below the confidence floor gets the unknown label and is unknown
  migration    a stored version whose unknown label equals one of its labels gets the unknown label renamed (a free name when `unknown` is taken), its hash matches its body, other
               versions are left alone, a second run changes nothing, and the migrated body validates
  evaluation   an expected label `other` is judged against the label `other`; the expected unknown label means "no label was chosen" and is correct for an unknown result only
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

HOME = tempfile.mkdtemp(prefix="lh-docintel-taxonomy-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "disabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.docintel import configs, evaluation  # noqa: E402
from app.docintel.classify import engine, taxonomy  # noqa: E402
from app.docintel.errors import DocIntelError  # noqa: E402
from app.docintel.models import UNKNOWN_LABEL, Taxonomy  # noqa: E402
from app.stores import docintel as store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + (f"  {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def body(unknown: dict | None = None, extra: list[dict] | None = None) -> dict:
    labels = [{"name": "invoice"}, {"name": "other"}, *(extra or [])]
    return {"name": "docs", "labels": labels, **({"unknown": unknown} if unknown is not None else {})}


def refused(unknown: dict, extra: list[dict] | None = None) -> str | None:
    try:
        configs.validate_body("taxonomy", body(unknown, extra))
    except DocIntelError as e:
        return e.code
    return None


def validation() -> None:
    check("default unknown label is the reserved name", Taxonomy.model_validate(body()).unknown.label == UNKNOWN_LABEL == "unknown")
    check("a label `other` is fine next to the default unknown label", refused({"mode": "label"}) is None)
    check("unknown label equal to a leaf is refused", refused({"mode": "label", "label": "other"}) == "taxonomy_invalid")
    check("the comparison ignores letter case", refused({"mode": "label", "label": "OTHER"}) == "taxonomy_invalid")
    check("unknown label equal to a group is refused", refused({"mode": "label", "label": "finance"}, [{"name": "finance", "children": [{"name": "bill"}]}]) == "taxonomy_invalid")
    check("unknown label equal to a nested path is refused", refused({"mode": "label", "label": "finance/bill"}, [{"name": "finance", "children": [{"name": "bill"}]}]) == "taxonomy_invalid")
    check("review mode does not use the label", refused({"mode": "review", "label": "other"}) is None)
    check("drop mode does not use the label", refused({"mode": "drop", "label": "other"}) is None)


def outcome() -> None:
    t = Taxonomy.model_validate(configs.validate_body("taxonomy", body({"mode": "label", "min_confidence": 0.5})))
    labels, unknown, review = engine._outcome({"invoice": 0.1, "other": 0.8}, t)
    check("a document on `other` is labelled other and is not unknown", [x.label for x in labels] == ["other"] and not unknown and not review, f"{labels} {unknown}")
    labels, unknown, _ = engine._outcome({"invoice": 0.3, "other": 0.3}, t)
    check("below the floor the unknown label is used and the result is unknown", [x.label for x in labels] == [UNKNOWN_LABEL] and unknown, f"{labels} {unknown}")


def migration() -> None:
    legacy = body({"mode": "label", "label": "other", "min_confidence": 0.5})
    taken = body({"mode": "label", "label": "other", "min_confidence": 0.5}, [{"name": "unknown"}])
    clean = body({"mode": "label", "label": "unknown", "min_confidence": 0.5})
    check("reserve_unknown_label renames a colliding label", (taxonomy.reserve_unknown_label(legacy) or {}).get("unknown", {}).get("label") == "unknown")
    check("reserve_unknown_label picks a free name", (taxonomy.reserve_unknown_label(taken) or {}).get("unknown", {}).get("label") == "unknown_")
    check("reserve_unknown_label leaves a clean body alone", taxonomy.reserve_unknown_label(clean) is None)
    check("reserve_unknown_label leaves review mode alone", taxonomy.reserve_unknown_label(body({"mode": "review", "label": "other"})) is None)

    # stored versions: 1.0.0 collides, 1.1.0 (a later, clean version) does not
    cfg = store.create_config("taxonomy", "legacy", "", None, "check", legacy, configs.content_hash(legacy), "first")
    store.add_version(cfg["id"], "1.1.0", clean, configs.content_hash(clean), "second", "check")
    check("the migration reports the one changed version", configs.migrate_unknown_labels() == 1)
    first, second = store.get_version(cfg["id"], "1.0.0"), store.get_version(cfg["id"], "1.1.0")
    check("the colliding version has the reserved unknown label", first["body"]["unknown"]["label"] == "unknown")
    check("its hash matches its body", first["content_hash"] == configs.content_hash(first["body"]))
    check("its changelog says what happened", "renamed" in first["changelog"] and first["changelog"].startswith("first"), first["changelog"])
    check("the other version is untouched", second["body"] == clean and second["changelog"] == "second" and second["content_hash"] == configs.content_hash(clean))
    check("a second run changes nothing", configs.migrate_unknown_labels() == 0)
    check("the migrated body validates", configs.validate_body("taxonomy", first["body"])["unknown"]["label"] == "unknown")
    ref, model, _ = configs.resolve(cfg["id"], "1.0.0")
    check("the migrated version resolves with its new hash", ref.content_hash == first["content_hash"] and model.unknown.label == "unknown")


def evaluation_labels() -> None:
    t = Taxonomy.model_validate(configs.validate_body("taxonomy", body({"mode": "label"})))
    job = SimpleNamespace(taxonomy=t)

    def verdict(expected: list[str], label: str | None) -> dict:
        cls = SimpleNamespace(labels=[SimpleNamespace(label=label or UNKNOWN_LABEL, confidence=0.9)], unknown=label is None)
        return evaluation._judge_label(job, {"expected_labels": expected}, cls)

    check("expected `other` is correct for a document classified other", verdict(["other"], "other")["correct"])
    check("expected `other` is wrong for an unknown result", not verdict(["other"], None)["correct"])
    check("the expected unknown label is correct for an unknown result", verdict([UNKNOWN_LABEL], None)["correct"])
    check("the expected unknown label is wrong for a classified document", not verdict([UNKNOWN_LABEL], "other")["correct"])
    check("the verdict marks the unknown result", verdict([UNKNOWN_LABEL], None)["unknown"] and not verdict(["other"], "other")["unknown"])


try:
    validation()
    outcome()
    migration()
    evaluation_labels()
finally:
    shutil.rmtree(HOME, ignore_errors=True)
if failures:
    print(f"\n{len(failures)} check(s) failed")
    sys.exit(1)
print("\nall passed")
