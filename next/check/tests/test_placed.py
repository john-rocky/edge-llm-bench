"""Publish small tables by hand so the guard has an independent expectation."""
import unittest
from copy import deepcopy

if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check.table import placed


def table(numbers=()):
    numbers = {str(i):dict(runtime="a", **n) for i,n in enumerate(numbers,1)}
    cell = dict(all=list(range(1,len(numbers)+1)))
    row = dict(id="row",machine="m",cells={"a":cell})
    return dict(rows=[row],numbers=numbers,runtimes=[dict(id="a",label="A.+"),dict(id="b",label="B")])


def cell(view):
    return view["rows"][0]["cells"]["a"]


class Placement(unittest.TestCase):
    def test_notes_and_links_come_from_the_lists(self):
        lists = dict(notes={"method": dict(title="How", text="Twice")},
                     options=dict(links=dict(value=[dict(label="Run", link="https://example.org")])))
        view = dict(table(), notes=[dict(title="How", text="Once")],
                    links=[dict(label="Run", link="https://example.net")])
        found = placed(view, deepcopy(view), lists)
        self.assertEqual({f["text"].split(".")[0] for f in found}, {"notes", "links"})
        self.assertTrue(all(set(f) == {"text"} for f in found))
        self.assertEqual(len(placed(view, view, {})), 2)

    def check(self, seen, written, lists):
        original = deepcopy((seen,written,lists))
        faults = placed(seen,written,lists)
        self.assertEqual((seen,written,lists),original)
        self.assertEqual(faults,[])

    def test_views_first_match_and_both_substitutions(self):
        lists = dict(words=[
            dict(text="{runtime}: * then *",views=["newest"],place="head",
                 short="* by {runtime}"),
            dict(text="{runtime}: *",place="details"),
            dict(text="stay",place="inline"),
            dict(text="*",place="head")])
        seen = table()
        text = "A.+: wind then rain"
        cell(seen)["beside"] = dict(newest=[dict(text=text,measure="speed"),"stay","Axx: wind"],
                                    day=[text])
        cell(seen)["beside_in"] = {"a~b":{"newest":[text,"B: snow"]}}
        written = deepcopy(seen)
        head = dict(text=text,head=True,short="wind by A.+")
        cell(written)["beside"] = dict(newest=[dict(head,measure="speed"),"stay",
                                               dict(text="Axx: wind",head=True)],
                                       day=[dict(text=text,details=True)])
        cell(written)["beside_in"] = {"a~b":{"newest":[head,dict(text="B: snow",details=True)]}}
        self.check(seen,written,lists)
        cell(written)["beside"]["newest"][0]["head"] = 1
        cell(written)["beside_in"]["a~b"]["newest"][1]["details"] = False
        written["numbers"]["9"] = {}
        faults = placed(seen,written,lists)
        self.assertEqual(len(faults),3)
        self.assertEqual({f["measure"] for f in faults if "row" in f},{"speed",None})
        for f in faults:
            if "row" in f:
                self.assertEqual((f["row"],f["runtime"],f["view"]),("row","a","newest"))
            else:
                self.assertEqual(f["number"],9)

    def test_release_collisions_across_rows_and_machines(self):
        lists = dict(short_names=[
            dict(runtime="a",release="old-*",label="v*"),
            dict(runtime="a",release="new-*",label="v*"),
            dict(runtime="a",release="*",label="other *")])
        seen = table([dict(release="old-1"),dict(release="new-1"),
                      dict(release="3",label="old-1"),dict(release="4",label="3"),
                      dict(release="old-1"),dict(release="new-2",label="existing")])
        cell(seen)["all"] = [1,3,4]
        seen["rows"].extend([dict(id="more",machine="m",cells={"a":dict(all=[2])}),
                             dict(id="elsewhere",machine="p",cells={"a":dict(all=[5,6])})])
        written = deepcopy(seen)
        del written["numbers"]["3"]["label"], written["numbers"]["4"]["label"]
        written["numbers"]["5"]["label"] = "v1"
        self.check(seen,written,lists)
        self.assertTrue(placed(seen,seen,lists))

    def test_multiple_builds_and_repeated_numbers(self):
        seen = table([dict(release="r",settings=dict(build=b)) for b in ("A","B","A")] +
                     [dict(release="r"),dict(release="s"),dict(release="s")])
        lists = dict(short_names=[dict(runtime="a",release="*",label="name *")])
        written = deepcopy(seen)
        for i,name in enumerate(["r A","r B","r A",None,"name s","name s"],1):
            if name:
                written["numbers"][str(i)]["label"] = name
        self.check(seen,written,lists)
        written["numbers"]["4"]["label"] = "r"
        fault, = placed(seen,written,lists)
        self.assertEqual((fault["row"], fault["number"], fault["runtimes"]), ("row",4,["a"]))
        self.assertIn("label",fault["text"])

    def test_a_short_name_of_one_program(self):
        """A line that names a program holds for the numbers of that program alone; the next line that fits is asked for the others."""
        lists = dict(short_names=[dict(runtime="a",program="py",release="*",label="py *"),
                                  dict(runtime="a",release="2*",label="two *")])
        seen = table([dict(release="1.1",program="py"),dict(release="1.1",program="swift"),
                      dict(release="2.0",program="swift"),dict(release="1.1")])
        written = deepcopy(seen)
        written["numbers"]["1"]["label"] = "py 1.1"
        written["numbers"]["3"]["label"] = "two .0"
        self.check(seen,written,lists)
        for i in ("2","4"):
            wrong = deepcopy(written)
            wrong["numbers"][i]["label"] = "py 1.1"
            self.assertEqual(len(placed(seen,wrong,lists)),1)

    def test_what_a_word_keeps_back_has_a_form_it_can_have(self):
        """`holds` comes with the placing. What it says is worked out by the page's own check; here only the measures that it may name are asked."""
        lists = dict(words=[dict(text="far",place="details"),dict(text="*",place="head")])
        seen = table()
        seen["measures"] = [dict(id=m) for m in ("speed","prompt","wait")]
        cell(seen)["show"] = {"newest":{"wait":1,"speed":1}}
        cell(seen)["beside"] = {"newest":["load",dict(text="old",measure="wait"),"far"]}
        cell(seen)["beside_in"] = {"a~b":{"newest":["load"]}}
        written = deepcopy(seen)
        cell(written)["beside"]["newest"] = [dict(text="load",head=True,holds=["speed","wait"]),
                                             dict(text="old",measure="wait",head=True,holds=["wait"]),
                                             dict(text="far",details=True)]
        cell(written)["beside_in"]["a~b"]["newest"] = [dict(text="load",head=True,holds=["wait"])]
        self.check(seen,written,lists)
        for place, holds in ((0,[]),(0,["prompt"]),(0,["wait","speed"]),(0,["wait","wait"]),(0,"speed"),(0,None),
                             (1,["speed"]),(1,["speed","wait"]),(2,["speed"])):
            wrong = deepcopy(written)
            cell(wrong)["beside"]["newest"][place]["holds"] = holds
            faults = placed(seen,wrong,lists)
            self.assertEqual([(f["row"],f["view"]) for f in faults],[("row","newest")],(place,holds))
        cell(written)["beside"]["newest"][0]["text"] = "other"
        self.assertEqual(len(placed(seen,written,lists)),1)

    def test_a_letter_is_the_list_s_word(self):
        """Check that only warnings marked letter in the words list get that flag in both beside and beside_in."""
        lists = dict(words=[dict(text="{runtime}: *% * bit", place="head", letter=True, short="{runtime}: mixed"), dict(text="*% * bit", place="head", letter=True),
                            dict(text="busy", place="head"), dict(text="late", place="details")])
        seen = table()
        cell(seen)["beside"] = dict(newest=["40% 8 bit", dict(text="busy", measure="speed"), "late", "other"])
        cell(seen)["beside_in"] = {"a~b": {"newest": ["B: 40% 8 bit"]}}
        written = deepcopy(seen)
        cell(written)["beside"]["newest"] = [dict(text="40% 8 bit", head=True, letter=True), dict(text="busy", measure="speed", head=True), dict(text="late", details=True), "other"]
        cell(written)["beside_in"]["a~b"]["newest"] = [dict(text="B: 40% 8 bit", head=True, letter=True, short="B: mixed")]
        self.check(seen, written, lists)
        good = deepcopy(written)
        cell(written)["beside"]["newest"][0]["holds"] = ["speed"]       # The holds field identifies affected measures independently of the letter flag.
        cell(seen)["show"] = cell(written)["show"] = {"newest": {"speed": 1}}
        seen["measures"] = written["measures"] = [dict(id="speed")]
        self.check(seen, written, lists)
        for group, at, change in (("beside", 0, None), ("beside", 0, False), ("beside", 0, 1), ("beside_in", 0, None), ("beside", 1, True), ("beside", 2, True)):
            with self.subTest(group=group, at=at, change=change):
                wrong = deepcopy(good)
                word = (cell(wrong)[group] if group == "beside" else cell(wrong)[group]["a~b"])["newest"][at]
                word.pop("letter", None) if change is None else word.update(letter=change)
                plain = deepcopy(seen)
                [x.pop(k, None) for x in (plain, wrong) for k in ("measures",)], cell(plain).pop("show")
                faults = placed(plain, wrong, lists)
                self.assertEqual([(f["row"], f["view"]) for f in faults], [("row", "newest")])
                self.assertIn("letter", faults[0]["text"])

    def labelled(self):
        """A cell with two numbers beside a cell with one, and the word on a labelled width said of each."""
        word = "bits as labelled, not read from the file"
        lists = dict(words=[dict(text=t,place="head") for t in (word,"{runtime}: "+word,"busy")])
        seen = table([dict(release="1",labels=["Q4","4bit"]),dict(release="2",labels=["w4","Q4"]),
                      dict(release="3",labels=["INT4"])])
        cell(seen).update(all=[1,2],show={"newest":{"wait":2,"speed":1},"day":{"speed":1}})
        seen["rows"][0]["cells"]["b"] = dict(all=[3],show={"newest":{"speed":3,"wait":3}})
        cell(seen)["beside"] = dict(day=[word],newest=[word,dict(text=word,measure="speed"),
                                    dict(text="B: "+word,measure="wait"),"busy","busy: "+word])
        cell(seen)["beside_in"] = {"a~b":{"newest":["B: "+word]}}
        written = deepcopy(seen)
        cell(written)["beside"] = dict(
            day=[dict(text=word,head=True,labels=["Q4","4bit"])],
            newest=[dict(text=word,head=True,labels=["w4","Q4","4bit"]),
                    dict(text=word,measure="speed",head=True,labels=["Q4","4bit"]),
                    dict(text="B: "+word,measure="wait",head=True,labels=["INT4"]),
                    dict(text="busy",head=True),"busy: "+word])
        cell(written)["beside_in"]["a~b"]["newest"] = [dict(text="B: "+word,head=True,labels=["INT4"])]
        return seen,written,lists

    def test_labels_of_a_labelled_width(self):
        seen,written,lists = self.labelled()
        self.check(seen,written,lists)
        for place, labels in ((0,None),(0,[]),(0,["Q4","4bit","w4"]),(0,["w4","Q4"]),(1,["Q4","4bit",""]),(1,"Q4"),
                              (1,["w4","Q4","4bit"]),(2,None),(2,["Q4","4bit"]),(3,["Q4"]),(3,[])):
            with self.subTest(place=place,labels=labels):
                wrong = deepcopy(written)
                word = cell(wrong)["beside"]["newest"][place]
                word.pop("labels",None) if labels is None else word.update(labels=labels)
                faults = placed(seen,wrong,lists)
                self.assertEqual({(f["row"],f["runtime"],f["view"]) for f in faults},{("row","a","newest")})
                self.assertTrue(all(f"newest.{place}.labels" in f["text"] for f in faults),faults)
        wrong = deepcopy(written)
        cell(wrong)["beside"]["newest"][4] = dict(text="busy: bits as labelled, not read from the file",labels=["Q4"])
        self.assertEqual(len(placed(seen,wrong,lists)),1)
        wrong = deepcopy(written)
        del cell(wrong)["beside_in"]["a~b"]["newest"][0]["labels"]
        self.assertEqual(len(placed(seen,wrong,lists)),1)

    def test_a_labelled_width_without_a_label_is_never_right(self):
        seen,written,lists = self.labelled()
        for view in (seen,written):
            del view["numbers"]["3"]["labels"]
        for labels in (None,[],[""],["INT4"]):
            with self.subTest(labels=labels):
                word = cell(written)["beside"]["newest"][2]
                word.pop("labels",None) if labels is None else word.update(labels=labels)
                self.assertTrue([f for f in placed(seen,written,lists) if "beside.newest.2.labels" in f["text"]])

    def test_no_match_keeps_shape_and_order(self):
        seen = table()
        cell(seen)["beside"] = dict(day=["word",dict(text="word",measure="x")])
        self.check(seen,deepcopy(seen),{})
        written = deepcopy(seen)
        cell(written)["beside"]["day"].reverse()
        self.assertEqual(len(placed(seen,written,{})),2)


if __name__ == "__main__":
    unittest.main()
