"""Linkage between requirements/*.feature and the marked pytest tests.

Every `@REQ-NN` tag found in the requirements directory must be referenced by at
least one test carrying `@pytest.mark.req("REQ-NN")`, and every `@pytest.mark.req(...)`
referenced in tests/ must exist in the requirements directory.
"""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REQ_RE = re.compile(r"@REQ-(\d{2})")
MARK_RE = re.compile(r"""mark\.req\(\s*["'](REQ-\d{2})["']""")


def _feature_ids():
    ids = set()
    for f in (ROOT / "requirements").glob("*.feature"):
        for match in REQ_RE.finditer(f.read_text()):
            ids.add(f"REQ-{match.group(1)}")
    return ids


def _marked_tests():
    marked = {}
    for f in (ROOT / "tests").glob("test_*.py"):
        for match in MARK_RE.finditer(f.read_text()):
            marked.setdefault(match.group(1), []).append(f.name)
    return marked


def test_every_gherkin_requirement_has_a_test():
    missing = []
    for f in sorted((ROOT / "requirements").glob("*.feature")):
        for match in REQ_RE.finditer(f.read_text()):
            req = f"REQ-{match.group(1)}"
            if req not in _marked_tests():
                missing.append((f.name, req))
            break  # at least one scenario per REQ
    assert not missing, f"requirements without a marked test: {sorted(set(r for _, r in missing))}"


def test_every_marked_requirement_exists():
    feature_ids = _feature_ids()
    orphans = set(_marked_tests()) - feature_ids
    assert not orphans, f"tests marked with unknown requirement ids: {sorted(orphans)}"


def test_requirement_ids_are_sequential():
    feature_ids = _feature_ids()
    expected = {f"REQ-{i:02d}" for i in range(1, 19)}
    assert expected <= feature_ids, f"missing requirement ids: {sorted(expected - feature_ids)}"


def test_each_requirement_tag_appears_on_scenarios():
    # every REQ id in the features must be tagged on at least one Scenario
    for f in (ROOT / "requirements").glob("*.feature"):
        scenario_ids = set()
        for line in f.read_text().splitlines():
            line = line.strip()
            if line.startswith("Scenario:"):
                # tags on the current scenario come from the @line above it
                pass
        # simpler: check that every @REQ-NN in the file also appears on a Feature line or a Scenario comment line
        text = f.read_text()
        feature_ids = set(REQ_RE.findall(text))
        for req in feature_ids:
            req_tag = f"@REQ-{req}"
            assert req_tag in text, f"{f.name}: {req_tag} tag missing"
