"""Self-test for scripts/gate_event_envelope.py — proves it FAILS on planted violations."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _event_gate_testutil import REASON, TmpRepo, run_gate, write

G = "gate_event_envelope.py"

TOPICS_TS = "export const TOPICS = {\n  A_CREATED: 'a.thing.created',\n  A_DELETED: 'a.thing.deleted',\n  B_SEEN: 'b.thing.seen',\n} as const;\n"
REGISTRY_TS = (
    "import { TOPICS } from './types';\n"
    "export const SCHEMA_BY_TOPIC = {\n"
    "  [TOPICS.A_CREATED]: aCreatedV2,\n"
    "  [TOPICS.A_DELETED]: aDeletedV1,\n"
    "  [TOPICS.B_SEEN]: bSeenV2,\n"
    "};\n"
)
SCHEMAS = {
    "a.created.ts": "export const aCreatedV2 = EnvelopeV2Schema.extend({ payload: z.object({}) });\n",
    "a.deleted.ts": "export const aDeletedV1 = z.object({ id: z.string() });\n",
    "b.seen.ts": "export const bSeenV2 = parseEnvelope(z.object({}));\n",
}
PY_FULL = ("from types import MappingProxyType\n"
           "TOPICS = MappingProxyType({\n"
           "  'A_CREATED': 'a.thing.created',\n"
           "  'A_DELETED': 'a.thing.deleted',\n"
           "  'B_SEEN': 'b.thing.seen',\n"
           "})\n"
           "SCHEMA_BY_TOPIC = MappingProxyType({\n"
           "  TOPICS['A_CREATED']: object(),\n"
           "  TOPICS['A_DELETED']: object(),\n"
           "  TOPICS['B_SEEN']: object(),\n"
           "})\n")


def policy(**over):
    p = {
        "owner": "@o", "mode": "ratchet", "$comment": ["c"], "minTopics": 3, "knownUnhandled": [], "exempt": [],
        "registry": {"path": "shared/registry.ts", "topicsPath": "shared/types.ts", "schemasDir": "shared/schemas"},
        "envelope": {},  # default markers: the real contract names
        "parity": {"pythonMirror": "py/registry.py"},
    }
    p.update(over)
    return p


def build(r, *, registry=REGISTRY_TS, schemas=None, py=PY_FULL):
    write(r, "shared/types.ts", TOPICS_TS)
    write(r, "shared/registry.ts", registry)
    for name, body in (schemas or SCHEMAS).items():
        write(r, f"shared/schemas/{name}", body)
    if py is not None:
        write(r, "py/registry.py", py)


class EnvelopeGate(unittest.TestCase):
    def test_v1_schema_fails(self):
        with TmpRepo() as r:
            build(r)
            code, out = run_gate(G, r, policy())
            self.assertEqual(code, 1, out)
            self.assertIn("a.thing.deleted", out)
            self.assertIn("not on envelope v2", out)

    def test_all_v2_and_parity_passes(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = EnvelopeV2Schema.extend({});\n"
            build(r, schemas=s)
            code, out = run_gate(G, r, policy())
            self.assertEqual(code, 0, out)
            self.assertIn("gate-event-envelope: OK", out)

    def test_required_fields_alternative_counts_as_v2(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = ("export const aDeletedV1 = z.object({ eventId: z.string(), aggregateType: z.string(),"
                                 " aggregateId: z.string(), aggregateVersion: z.number() });\n")
            build(r, schemas=s)
            self.assertEqual(run_gate(G, r, policy())[0], 0)

    def test_bare_alias_is_followed(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = baseV2;\nexport const baseV2 = EnvelopeV2Schema.extend({});\n"
            build(r, schemas=s)
            self.assertEqual(run_gate(G, r, policy())[0], 0)

    def test_known_unhandled_topic_warns(self):
        with TmpRepo() as r:
            build(r)
            code, out = run_gate(G, r, policy(knownUnhandled=["a.thing.deleted"]))
            self.assertEqual(code, 0, out)
            self.assertIn("::warning", out)

    def test_fixed_topic_still_listed_fails(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = EnvelopeV2Schema.extend({});\n"
            build(r, schemas=s)
            code, out = run_gate(G, r, policy(knownUnhandled=["a.thing.deleted"]))
            self.assertEqual(code, 1, out)
            self.assertIn("now compliant", out)

    def test_new_topic_beside_known_debt_fails(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["b.seen.ts"] = "export const bSeenV2 = z.object({});\n"
            build(r, schemas=s)
            code, out = run_gate(G, r, policy(knownUnhandled=["a.thing.deleted"]))
            self.assertEqual(code, 1, out)
            self.assertIn("b.thing.seen", out)

    def test_missing_python_mirror_is_a_finding_not_green(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = EnvelopeV2Schema.extend({});\n"
            build(r, schemas=s, py=None)
            code, out = run_gate(G, r, policy())
            self.assertEqual(code, 1, out)
            self.assertIn("parity:python-mirror-missing", out)

    def test_missing_python_mirror_known_unhandled_is_warn(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = EnvelopeV2Schema.extend({});\n"
            build(r, schemas=s, py=None)
            code, out = run_gate(G, r, policy(knownUnhandled=["parity:python-mirror-missing"]))
            self.assertEqual(code, 0, out)

    def test_python_mirror_missing_topic_and_extra_topic_fail(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = EnvelopeV2Schema.extend({});\n"
            py = ("TOPICS = {'A_CREATED': 'a.thing.created', 'B_SEEN': 'b.thing.seen', "
                  "'A_EXTRA': 'a.thing.extra'}\n"
                  "SCHEMA_BY_TOPIC = {TOPICS['A_CREATED']: object(), TOPICS['B_SEEN']: object(), "
                  "TOPICS['A_EXTRA']: object()}\n")
            build(r, schemas=s, py=py)
            code, out = run_gate(G, r, policy())
            self.assertEqual(code, 1, out)
            self.assertIn("parity:a.thing.deleted", out)
            self.assertIn("parity-extra:a.thing.extra", out)

    def test_parity_mode_ignores_envelope_findings(self):
        with TmpRepo() as r:
            build(r)  # a.thing.deleted is v1, but mirror is complete
            self.assertEqual(run_gate(G, r, policy(), "--parity")[0], 0)
        with TmpRepo() as r:
            build(r, py=None)
            self.assertEqual(run_gate(G, r, policy(), "--parity")[0], 1)

    def test_python_dlq_and_foreign_domain_strings_ignored(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = EnvelopeV2Schema.extend({});\n"
            py = PY_FULL + "X = 'a.thing.created.dlq'\nY = 'os.path'\n"
            build(r, schemas=s, py=py)
            self.assertEqual(run_gate(G, r, policy())[0], 0)

    def test_python_topics_must_come_from_registry_not_comments_or_diagnostics(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = EnvelopeV2Schema.extend({});\n"
            py = PY_FULL + "# 'a.thing.extra'\nDIAGNOSTIC = 'a.thing.extra'\n"
            build(r, schemas=s, py=py)
            self.assertEqual(run_gate(G, r, policy())[0], 0)

    def test_python_registry_allows_mixed_literal_and_constant_keys(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = EnvelopeV2Schema.extend({});\n"
            py = """from types import MappingProxyType
TOPICS = MappingProxyType({
    'A_DELETED': 'a.thing.deleted',
    'B_SEEN': 'b.thing.seen',
})
SCHEMA_BY_TOPIC = MappingProxyType({
    'a.thing.created': object(),
    TOPICS['A_DELETED']: object(),
    TOPICS['B_SEEN']: object(),
})
"""
            build(r, schemas=s, py=py)
            code, out = run_gate(G, r, policy())
            self.assertEqual(code, 0, out)

    def test_registry_removal_detected_even_when_topic_string_remains(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = EnvelopeV2Schema.extend({});\n"
            py = PY_FULL.replace("  TOPICS['A_DELETED']: object(),\n", "")
            py += "DIAGNOSTIC = 'a.thing.deleted'\n"
            build(r, schemas=s, py=py)
            code, out = run_gate(G, r, policy())
            self.assertEqual(code, 1, out)
            self.assertIn("parity:a.thing.deleted", out)

    def test_floor_catches_registry_parsing_to_nothing(self):
        with TmpRepo() as r:
            build(r, registry="export const SCHEMA_BY_TOPIC = {};\n")
            code, out = run_gate(G, r, policy(minTopics=3, knownUnhandled=["parity:python-mirror-missing"]))
            self.assertEqual(code, 1, out)
            self.assertIn("minTopics", out)

    def test_unresolvable_topics_constant_fails_closed(self):
        with TmpRepo() as r:
            build(r, registry="export const S = { [TOPICS.NOPE]: x };\n")
            code, out = run_gate(G, r, policy())
            self.assertEqual(code, 1, out)
            self.assertIn("cannot be resolved", out)

    def test_missing_registry_fails_closed(self):
        with TmpRepo() as r:
            code, out = run_gate(G, r, policy())
            self.assertEqual(code, 1, out)
            self.assertIn("missing or unreadable", out)

    def test_missing_schema_is_a_finding(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            del s["b.seen.ts"]
            build(r, schemas=s)
            code, out = run_gate(G, r, policy())
            self.assertEqual(code, 1, out)
            self.assertIn("bSeenV2", out)

    def test_exempt_rules(self):
        with TmpRepo() as r:
            build(r)
            ok = policy(exempt=[{"name": "a.thing.deleted", "reason": REASON}])
            self.assertEqual(run_gate(G, r, ok)[0], 0)
            short = policy(exempt=[{"name": "a.thing.deleted", "reason": "x"}])
            self.assertEqual(run_gate(G, r, short)[0], 1)
            stale = policy(exempt=[{"name": "no.such.topic", "reason": REASON}, {"name": "a.thing.deleted", "reason": REASON}])
            code, out = run_gate(G, r, stale)
            self.assertEqual(code, 1, out)
            self.assertIn("stale exemption", out)

    def test_exempt_parity_item_for_python_less_repo(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = EnvelopeV2Schema.extend({});\n"
            build(r, schemas=s, py=None)
            ok = policy(exempt=[{"name": "parity:python-mirror-missing", "reason": REASON}])
            self.assertEqual(run_gate(G, r, ok)[0], 0)

    def test_malformed_and_missing_policy_fail_closed(self):
        with TmpRepo() as r:
            build(r)
            self.assertEqual(run_gate(G, r, None)[0], 1)
            self.assertEqual(run_gate(G, r, None, raw_policy="{")[0], 1)
            bad = policy()
            del bad["parity"]
            self.assertEqual(run_gate(G, r, bad)[0], 1)
            zero = policy(minTopics=0)
            self.assertEqual(run_gate(G, r, zero)[0], 1)

    def test_not_applicable_is_declared_loudly_and_needs_a_reason(self):
        with TmpRepo() as r:
            na = {"owner": "@o", "$comment": ["c"], "mode": "ratchet", "minTopics": 1, "knownUnhandled": [], "exempt": [],
                  "notApplicable": {"reason": REASON}}
            code, out = run_gate(G, r, na)
            self.assertEqual(code, 0, out)
            self.assertIn("NOT APPLICABLE", out)
            na["notApplicable"] = {"reason": "short"}
            self.assertEqual(run_gate(G, r, na)[0], 1)

    def test_not_applicable_contradicting_a_real_registry_fails(self):
        with TmpRepo() as r:
            build(r)
            na = policy()
            na["notApplicable"] = {"reason": REASON}
            self.assertEqual(run_gate(G, r, na)[0], 1)

    def test_report_lists_topics_and_suggested_known(self):
        with TmpRepo() as r:
            build(r, py=None)
            code, out = run_gate(G, r, policy(), "--report")
            self.assertEqual(code, 0, out)
            self.assertIn("a.thing.deleted", out)
            self.assertIn("parity:python-mirror-missing", out)
            self.assertIn("suggested knownUnhandled", out)
            tail = out[out.index("suggested knownUnhandled"):]
            arr = json.loads(tail[tail.index("["): tail.index("]") + 1])
            self.assertIn("a.thing.deleted", arr)


    def test_baseline_pending_with_v1_topics_exits_zero_with_warning(self):
        with TmpRepo() as r:
            build(r, py=None)
            code, out = run_gate(G, r, policy(mode="baseline-pending"))
            self.assertEqual(code, 0, out)
            self.assertIn("baseline-pending", out)
            self.assertIn("suggested knownUnhandled", out)
            self.assertIn("a.thing.deleted", out)
            self.assertEqual(run_gate(G, r, policy(mode="ratchet"))[0], 1)

    def test_baseline_pending_still_fails_closed(self):
        with TmpRepo() as r:
            self.assertEqual(run_gate(G, r, policy(mode="baseline-pending"))[0], 1)  # no registry
            build(r)
            self.assertEqual(run_gate(G, r, None, raw_policy="{")[0], 1)
            self.assertEqual(run_gate(G, r, policy(mode="baseline-pending", minTopics=99))[0], 1)
            self.assertEqual(run_gate(G, r, policy(mode="baseline-pending", minTopics=0))[0], 1)

    def test_missing_mode_fails(self):
        with TmpRepo() as r:
            build(r)
            p = policy()
            del p["mode"]
            self.assertEqual(run_gate(G, r, p)[0], 1)

    def test_default_markers_are_the_real_contract_names(self):
        with TmpRepo() as r:
            s = dict(SCHEMAS)
            s["a.deleted.ts"] = "export const aDeletedV1 = z.object({ n: 1 });\n"
            build(r, schemas=s)
            self.assertEqual(run_gate(G, r, policy())[0], 1)  # no marker -> v1
            s["a.deleted.ts"] = "export const aDeletedV1 = parseEnvelope(x);\n"
            build(r, schemas=s)
            self.assertEqual(run_gate(G, r, policy())[0], 0)
            s["a.deleted.ts"] = "export const aDeletedV1 = envelopeV2('x');\n"  # the OLD guess is not v2
            build(r, schemas=s)
            self.assertEqual(run_gate(G, r, policy())[0], 1)


if __name__ == "__main__":
    unittest.main()
