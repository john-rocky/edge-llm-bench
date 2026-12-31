"""Audit launch evidence even when the publication repeats the same mistake."""
import unittest

if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check import stand_in, table
from next.check.evidence import Evidence
from next.check.tests.test_table import catalog, cell, launch
from next.check.tests.test_v5 import RATE, TOTAL, Witness, obj

WORD = "bits as labelled, not read from the file"


def told(i, label, **keys):
    return launch(i, col=4, bits_label=label, bits_told=True, **keys)


class LaunchFacts(unittest.TestCase):
    def setUp(self):
        self.data = catalog()

    def audit(self, *xs):
        docs = stand_in.produce(xs, self.data)
        errors = table.faults(xs, self.data, *docs)
        return [e["text"].split(" [")[0] for e in errors]

    def test_width_at_start_only(self):
        for label, bits in (("UD-Q4_K_M","4"), ("QaT int8-bit","8"), ("w4 bit","4"),
                            ("Q8_0","8"), ("8","8"), ("4bit","4"), ("INT4.0","4")):
            with self.subTest(label=label):
                x = launch(1, bits_label=label, bits_told=True, conditions={"bits":bits})
                self.assertEqual(self.audit(x), [])
                del x["bits_told"]
                self.assertEqual(self.audit(x), ["Launch 1 shows bits_told missing, expected True"])
                x["bits_told"] = True
                del x["conditions"]["bits"]
                self.assertEqual(self.audit(x), [f"Launch 1 shows conditions.bits missing, expected '{bits}'"])

    def test_no_supported_label(self):
        for label in ("model Q4", " Q8", "INT16", "Q40", "W8x", "4b", "fp8", ""):
            with self.subTest(label=label):
                x = launch(1, bits_label=label, conditions={})
                self.assertEqual(self.audit(x), [])
                x.update(conditions={"bits":"8"}, bits_told=True)
                self.assertEqual(self.audit(x), ["Launch 1 shows conditions.bits '8', expected missing",
                                                 "Launch 1 shows bits_told True, expected missing"])

    def test_file_width_wins_on_mark_and_alias_even_without_a_label(self):
        self.data["files"] = [dict(id="f", mark="original", also=["alias"], facts={"bits":"8"})]
        for mark in ("original", "alias"):
            with self.subTest(mark=mark):
                x = launch(1, file={"mark":mark}, conditions={"bits":"8"})
                self.assertEqual(self.audit(x), [])
                x["conditions"]["bits"] = "4"
                x["bits_label"] = "Q4"
                self.assertEqual(self.audit(x), ["Launch 1 shows conditions.bits '4', expected '8'"])
                x.update(conditions={"bits":"8"}, bits_label="8", bits_told=True)
                self.assertEqual(self.audit(x), ["Launch 1 shows bits_told True, expected missing"])

    def test_each_launch_checks_its_own_label(self):
        self.data["files"] = [dict(id="f", mark="name:1", facts={})]
        a = launch(1, bits_label="Q4", bits_told=True, conditions={"bits":"4"})
        b = launch(2, bits_label="4", bits_told=True, conditions={"bits":"4"})
        self.assertEqual(self.audit(a,b), [])
        b["bits_label"] = "8"
        self.assertEqual(self.audit(a,b), ["Launch 2 shows conditions.bits '4', expected '8'"])
        b["broken"] = "Stopped"
        self.assertEqual(self.audit(a,b), [])

    def test_legacy_and_false_claims(self):
        self.assertEqual(self.audit(launch(1)), [])
        x = launch(1, bits_told=False, conditions={})
        self.assertEqual(self.audit(x), ["Launch 1 shows bits_told False, expected missing"])
        x.update(bits_label="4", bits_told=1, conditions={"bits":"4"})
        self.assertEqual(self.audit(x), ["Launch 1 shows bits_told 1, expected True"])

    def test_width_from_nowhere_in_a_table_without_the_fields(self):
        self.assertEqual(self.audit(launch(1, col=4), launch(2, rt=2, col=4)), [])

    def test_width_from_nowhere_beside_a_launch_with_a_field(self):
        a = launch(1, col=4)
        nowhere = ["Launch 1 shows conditions.bits '4', expected missing"]
        for b in (told(2, "Q4", rt=2, mark=2), launch(2, rt=2, mark=2, conditions={}, bits_label="model Q4"),
                  launch(2, rt=2, mark=2, bits_label="Q4", broken="Stopped")):
            with self.subTest(b=b):
                self.data.pop("files", None)
                a["conditions"] = {"bits":"4"}
                self.assertEqual(self.audit(a,b), nowhere)
                self.data["files"] = [dict(id="f", mark="name:1", facts={"bits":"4"})]
                self.assertEqual(self.audit(a,b), [])
                self.data["files"][0]["facts"]["bits"] = "8"
                self.assertEqual(self.audit(a,b), ["Launch 1 shows conditions.bits '4', expected '8'"])
                self.data["files"][0]["facts"] = {}
                self.assertEqual(self.audit(a,b), nowhere)
                a["conditions"] = {}
                self.assertEqual(self.audit(a,b), [])

    def test_left_out_counts_split_starts_once(self):
        xs = [launch(i, id=lid, broken="Stopped") for i,lid in
              ((1,"job#1"), (1,"job#1#first"), (2,"job#2"), (3,"job#3#first"))]
        view,pairs,inputs = stand_in.produce(xs, self.data)
        entry, = view["left_out"]
        self.assertEqual(entry["launches"], 3)
        self.assertEqual(table.faults(xs,self.data,view,pairs,inputs), [])
        for count in (2,4):
            entry["launches"] = count
            errors = table.faults(xs,self.data,view,pairs,inputs)
            self.assertIn(f"shows launches {count} but the launches give 3", errors[0]["text"])

    def test_launches_kept_beside_their_set_count_split_starts_once(self):
        xs = [launch(i, id=lid, apart="kept beside its set", conditions=conditions) for i,lid,conditions in
              ((1,"job#1",{}), (1,"job#1#first",{"reply":"first"}), (2,"job#2",{}))]
        view,pairs,inputs = stand_in.produce(xs, self.data)
        entry, = view["kept_beside"]
        self.assertEqual(entry["launches"], 2)
        self.assertEqual(table.faults(xs,self.data,view,pairs,inputs), [])
        entry["launches"] = 3
        self.assertIn("shows launches 3 but the launches give 2", table.faults(xs,self.data,view,pairs,inputs)[0]["text"])


class LabelledWidth(Witness):
    def test_labels_of_a_number_in_the_order_of_the_starts(self):
        self.good(*(told(i, label, start=f"2026-03-01T0{hour}:00:00Z") for i,label,hour in
                    ((1,"Q4_K_M",3), (2,"4bit",1), (3,"Q4_K_M",2), (4,"4bit",4))))
        self.assertEqual(obj(self.docs)["labels"], ["4bit","Q4_K_M"])
        for wrong in (["Q4_K_M","4bit"], ["4bit"], ["4bit","Q4_K_M","4bit"], []):
            with self.subTest(wrong=wrong):
                self.spoil(lambda d:obj(d).update(labels=wrong), "shows labels")
        self.spoil(lambda d:obj(d).pop("labels"), "shows labels missing")

    def test_one_told_launch_brings_the_labels_of_all(self):
        xs = [launch(1, bits_label="Q4"), launch(2, bits_told=True, bits_label=""), launch(3, bits_label="4bit")]
        number, = Evidence(xs, self.data).numbers
        self.assertEqual(number.data["labels"], ["Q4","4bit"])
        self.assertEqual(number.data["words"], [WORD])

    def test_a_label_that_told_nothing_is_not_said(self):
        self.good(launch(1, bits_label="model Q4", conditions={}))
        self.assertNotIn("labels", obj(self.docs))
        self.assertNotIn(WORD, obj(self.docs).get("words",[]))
        self.words([])
        self.spoil(lambda d:obj(d).update(labels=["model Q4"]), "shows labels")

    def test_place_of_the_word(self):
        for mark, answer in ((8,"answers not checked"), (9,"answers failed the check")):
            with self.subTest(answer=answer):
                x = told(1, "Q4", mark=mark)
                x["file"].update(public=False, mix="2 bit 0.36, 4 bit 0.64")
                self.good(x)
                words = ["file not public", "36% 2 bit, 64% 4 bit", WORD, answer]
                self.assertEqual(obj(self.docs)["words"], words)
                self.words(words)
                self.spoil(lambda d:obj(d)["words"].remove(WORD), "shows words")
                self.spoil(lambda d:obj(d)["words"].reverse(), "shows words")
                self.spoil(lambda d:cell(d[0])["beside"]["newest"].remove(WORD), "shows beside")

    def test_a_rival_is_named_with_the_word_in_every_measure(self):
        self.data["columns"].append(dict(id="four", label="Four", when={"bits":"4"}))
        self.data["words"] = [dict(text="{runtime}: "+WORD, place="head")]
        self.data["files"] = [dict(id="read", mark="name:1", facts={"bits":"4"})]
        self.good(launch(1, rt=2, col=4, speed=120, ms=40), told(2, "Q4", mark=2))
        self.words([WORD])
        self.words([dict(text="Runtime 1: "+WORD, measure=m) for m in (RATE,TOTAL)], rt=2)


if __name__ == "__main__":
    unittest.main()
