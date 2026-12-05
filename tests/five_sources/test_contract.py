"""评测资料完整性；不需要数据库，不以模型答对作为资料有效的条件。"""
import json
from pathlib import Path
from unittest import TestCase


class FiveSourcesContract(TestCase):
    def test_contract(self):
        root = Path(__file__).resolve().parent / "data"
        def read(name):
            return json.loads((root/name).read_text(encoding="utf-8-sig"))
        docs, checks = read("materials.json"), read("checks.json")
        facts = read("facts.json")
        self.assertEqual(len(facts["事件"]), 2)
        keys = {d["id"]: d for d in docs}
        self.assertEqual(len(keys), len(docs))
        self.assertEqual({d["knowledge_type"] for d in docs}, {"rule","operation","lesson","progress"})
        previous = {}
        used = set()
        for q in checks:
            self.assertNotIn(q["id"], previous)
            must = set(q["must"]+q.get("also", []))
            forbidden = set(q["forbid"])
            self.assertFalse(must & forbidden)
            self.assertTrue((must | forbidden) <= keys.keys())
            self.assertEqual(q["behavior"] == "answer", bool(must))
            used.update(keys[k]["source_type"] for k in must)
            if q.get("previous"):
                parent = previous[q["previous"]]
                self.assertEqual((q["stage"],q["user"]), (parent["stage"],parent["user"]))
            previous[q["id"]] = q
        self.assertEqual(used, {"product_doc","project_plan","meeting_note","group_chat","case"})
        self.assertEqual({q["stage"] for q in checks}, {"候选","已确认","已生效","撤回后"})

